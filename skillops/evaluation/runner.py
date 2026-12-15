"""Chạy agent trên goldset, chấm bằng các scorer và ghi kết quả thành một run MLflow."""

from __future__ import annotations

import json
import statistics
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

import yaml

from skillops.evaluation.dataset import EvalCase, GoldsetLoader
from skillops.evaluation.gate import Gate
from skillops.evaluation.recipe import RunRecipe
from skillops.evaluation.scorers import Score, Scorer, ScorerFactory
from skillops.evaluation.tracing import EvalTracing
from skillops.utils import ConfigSingleton, LogManager

if TYPE_CHECKING:
    from skillops.agent import AgentResult
    from skillops.config import SkillOpsConfig

log = LogManager().get_logger(__name__)


@dataclass(frozen=True)
class SkillMeta:
    """Tên và metadata.version trong frontmatter của SKILL.md."""

    name: str
    version: str

    @classmethod
    def from_dir(cls, skill_dir: str | Path) -> SkillMeta:
        """Đọc frontmatter của <skill_dir>/SKILL.md; thiếu `name` -> ValueError."""
        text = (Path(skill_dir) / "SKILL.md").read_text(encoding="utf-8")
        parts = text.split("---")
        front = yaml.safe_load(parts[1]) if len(parts) >= 3 else None
        if not isinstance(front, dict) or "name" not in front:
            raise ValueError(f"{skill_dir}/SKILL.md thiếu frontmatter có `name`")
        version = (front.get("metadata") or {}).get("version", "0")
        return cls(str(front["name"]), str(version))

    def as_params(self) -> dict[str, str]:
        """Dạng param / tag ghi lên MLflow."""
        return {"skill_name": self.name, "skill_version": self.version}


@dataclass(frozen=True)
class EvalOutcome:
    """Kết quả một lần chấm: run_id (None nếu không ghi MLflow), metric, gate."""

    run_id: str | None
    metrics: dict[str, float]
    rows: list[dict[str, Any]]
    gate_failed: list[str]

    @property
    def passed(self) -> bool:
        """Đạt mọi ngưỡng gate."""
        return not self.gate_failed


@dataclass(frozen=True)
class EvalTarget:
    """Thông tin bản skill đang chấm, ghi vào run MLflow."""

    target: str
    run_name: str
    params: dict[str, Any]
    digest: str
    log_source: bool = False


class Evaluator(metaclass=ConfigSingleton):
    """Singleton: chấm thư mục skill trên goldset của config.

    Evaluator(cfg).score_cases(agent, cases)    # chỉ chấm, không cần MLflow
    Evaluator(cfg).evaluate(skill_dir, target)  # chấm + ghi run MLflow
    """

    # Lỗi của scorer ở một mẫu chỉ làm mẫu đó không có điểm; lỗi khác dừng cả lần chấm.
    SCORER_ERRORS: ClassVar[tuple[type[Exception], ...]] = (
        ArithmeticError,
        AttributeError,
        LookupError,
        OSError,
        RuntimeError,
        TypeError,
        ValueError,
    )

    def __init__(self, cfg: SkillOpsConfig, scorers: list[Scorer] | None = None):
        """scorers bỏ trống: dựng từ cfg.eval.scorers."""
        self.cfg = cfg
        factory = ScorerFactory()
        self.scorers = (
            scorers
            if scorers is not None
            else factory.build_all(cfg.eval.scorers, cfg.root)
        )
        self.gate = Gate.from_config(cfg.eval.gate, cfg.eval.compare_metric)

    def load_cases(self) -> list[EvalCase]:
        """Đọc goldset theo cfg.eval."""
        ev = self.cfg.eval
        return GoldsetLoader().load(
            self.cfg.dataset_path, ev.input_field, ev.expected_field
        )

    @staticmethod
    def cell(value: Any) -> Any:
        """Giá trị trong bảng kết quả: dict/list thành chuỗi JSON cho log_table."""
        if isinstance(value, (dict, list)):
            return json.dumps(value, ensure_ascii=False)
        return value

    def score_cases(
        self,
        agent: Any,
        cases: list[EvalCase],
        skill_dir: Path | None = None,
        tracing: EvalTracing | None = None,
    ) -> tuple[list[dict[str, Any]], dict[str, float]]:
        """Gọi agent trên từng mẫu, chấm bằng mọi scorer -> (các dòng, metric).

        tracing: mỗi mẫu một trace (span gốc skill_agent), điểm ghi thành assessment
        của trace đó; dòng kết quả có thêm cột trace_id.
        """
        base = skill_dir if skill_dir is not None else getattr(agent, "skill_dir", None)
        for scorer in self.scorers:
            scorer.setup(Path(base or "."))
        tracing = tracing or EvalTracing(self.cfg.eval, enabled=False)
        rows = []
        for i, case in enumerate(cases, 1):
            result, trace_id = tracing.invoke(agent, case)
            row = self._score_one(i, result, case)
            if trace_id:
                row["trace_id"] = trace_id
            tracing.add(trace_id, i, case, row)
            rows.append(row)
        tracing.flush(self.scorers)
        metrics: dict[str, float] = {}
        for scorer in self.scorers:
            values = [r[scorer.name] for r in rows if r[scorer.name] is not None]
            if values:
                metrics[scorer.name] = sum(values) / len(values)
        latencies = [r["latency_ms"] for r in rows]
        metrics["latency_p50_ms"] = statistics.median(latencies) if latencies else 0.0
        metrics.update(self.token_metrics(rows))
        return rows, metrics

    @staticmethod
    def token_metrics(rows: list[dict[str, Any]]) -> dict[str, float]:
        """Tổng token (input / output / total) và token trung bình mỗi mẫu.

        Chỉ có khi eval.trace bật (token lấy từ trace); thiếu thì trả {}.
        """
        with_tokens = [r for r in rows if r.get("total_tokens") is not None]
        if not with_tokens:
            return {}
        sums = {
            k: float(sum(r.get(k) or 0 for r in with_tokens))
            for k in ("input_tokens", "output_tokens", "total_tokens")
        }
        return {**sums, "tokens_per_sample": sums["total_tokens"] / len(with_tokens)}

    def _score_one(
        self, index: int, result: AgentResult, case: EvalCase
    ) -> dict[str, Any]:
        """Một dòng kết quả: input, đáp án, câu trả lời, điểm của từng scorer."""
        row: dict[str, Any] = {
            "inputs": case.inputs,
            "expected": self.cell(case.expected),
            "output": self.cell(result.value),
            "valid_json": result.valid_json,
            "latency_ms": result.latency_ms,
        }
        for scorer in self.scorers:
            score = self._safe_score(scorer, result, case, index)
            row[scorer.name] = score.value
            if score.rationale:
                row[f"{scorer.name}_rationale"] = score.rationale
        scores = {s.name: row[s.name] for s in self.scorers}
        if any(v is not None and v < 1 for v in scores.values()):
            # goldset không phải dữ liệu người dùng nên ghi đủ nội dung để sửa skill
            log.warning(
                "eval.sample.wrong",
                "Agent trả lời chưa đạt",
                index=index,
                text=case.inputs,
                expected=row["expected"],
                output=row["output"],
                scores=scores,
            )
        else:
            log.debug(
                "eval.sample", "Mẫu đạt", index=index, latency_ms=result.latency_ms
            )
        return row

    def _safe_score(
        self, scorer: Scorer, result: AgentResult, case: EvalCase, index: int
    ) -> Score:
        """Chấm một mẫu; lỗi trong SCORER_ERRORS -> Score(None) kèm lý do, cảnh báo."""
        try:
            return Score.of(scorer.score(result, case))
        except self.SCORER_ERRORS as e:
            log.warning(
                "eval.scorer.failed",
                "Scorer lỗi trên mẫu này",
                scorer=scorer.name,
                index=index,
                error=str(e),
            )
            return Score(None, f"lỗi: {e}")

    def evaluate(self, skill_dir: Path, target: EvalTarget) -> EvalOutcome:
        """Chấm một thư mục skill, LUÔN ghi kết quả thành run MLflow (kèm eval.log)."""
        import mlflow

        mlflow.set_experiment(self.cfg.mlflow.experiment)
        tags = {"eval_target": target.target}
        with mlflow.start_run(run_name=target.run_name, tags=tags) as run:
            run_id = run.info.run_id
            log_file = Path(tempfile.mkdtemp(prefix="evallog_")) / "eval.log"
            context = LogManager.bind_context(
                run_id=run_id, skill_uri=target.params["skill_uri"]
            )
            with context, LogManager().capture(log_file):
                outcome = self._run(skill_dir, target, run_id)
        mlflow.log_artifact(str(log_file), "logs", run_id=run_id)
        return outcome

    def _run(self, skill_dir: Path, target: EvalTarget, run_id: str) -> EvalOutcome:
        """Thân của evaluate: chấm, ghi params / metrics / bảng kết quả lên run."""
        import mlflow
        import pandas as pd

        from skillops.agent import AgentFactory

        cfg, meta, dataset = (
            self.cfg,
            SkillMeta.from_dir(skill_dir),
            self.cfg.dataset_path,
        )
        log.info(
            "eval.start",
            "Bắt đầu chấm điểm",
            eval_target=target.target,
            skill_version=meta.version,
            eval_data=cfg.relpath(dataset),
            model=cfg.agent.model,
            scorers=[s.name for s in self.scorers],
        )
        if cfg.eval.trace:
            # mỗi lần agent.invoke là một trace, gắn vào run đang mở (tab Traces)
            import mlflow.langchain

            mlflow.langchain.autolog(log_traces=True, silent=True)
        agent: Any = AgentFactory().build(skill_dir, cfg.agent, cfg.root)
        if cfg.eval.mode == "a2a":
            from skillops.evaluation.a2a_eval import A2AEvalAgent

            agent = A2AEvalAgent(agent, skill_dir, cfg.root)
        try:
            rows, metrics = self.score_cases(
                agent,
                self.load_cases(),
                skill_dir,
                EvalTracing(cfg.eval, enabled=cfg.eval.trace),
            )
        finally:
            if cfg.eval.trace:
                mlflow.langchain.autolog(disable=True, silent=True)
            if hasattr(agent, "close"):
                agent.close()
        mlflow.log_params(
            {
                **meta.as_params(),
                **target.params,
                "skill_digest": target.digest,
                "eval_data": cfg.relpath(dataset),
                "eval_data_digest": GoldsetLoader.digest(dataset),
                "eval_size": len(rows),
                "model": cfg.agent.model,
                "scorers": ",".join(s.name for s in self.scorers),
                "gate": json.dumps(self.gate.as_dict()),
            }
        )
        mlflow.log_metrics(metrics)
        mlflow.log_table(pd.DataFrame(rows), "eval/results.json")
        RunRecipe().log(cfg, self.scorers, self.gate)
        if target.log_source:  # bản local chưa nằm trong kho: lưu kèm nội dung đã chấm
            mlflow.log_artifacts(str(skill_dir), "skill_src")
        failed = self.gate.failures(metrics)
        # kết quả gate hiện ở khung Run Details của tab GenAI (Evaluation runs)
        mlflow.set_tags(
            {
                "gate_passed": str(not failed).lower(),
                "gate_failed": ",".join(failed) or "-",
            }
        )
        log.info(
            "eval.done",
            "Chấm điểm xong" + (", chưa đạt ngưỡng gate" if failed else ""),
            **{k: round(v, 4) for k, v in metrics.items()},
            total=len(rows),
            gate_passed=not failed,
            gate_failed=failed or None,
        )
        return EvalOutcome(run_id, metrics, rows, failed)
