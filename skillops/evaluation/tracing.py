"""Trace và assessment cho từng mẫu eval: điểm hiện trong tab Evaluation runs (GenAI).

Khi `eval.trace: true`, mỗi mẫu goldset là một trace gắn vào run eval:

    skill_agent (span gốc, AGENT)   inputs = cột input goldset, outputs = JSON trả lời
      └─ LangGraph / model / tools  mlflow.langchain.autolog (agent đọc gì, chạy gì)

Sau khi chấm, trace được gắn assessment:

    expectation  <cột đáp án>       đáp án trong goldset (vd label)
    feedback     <tên scorer>       điểm 0..1 của scorer (accuracy, co_ly_do...) + lý do
    feedback     latency_ms         thời gian agent trả lời mẫu này (ms)
    token usage  (của trace)        MLflow cộng từ các span model (cột Tokens); flush()
                                    chép vào dòng kết quả: input / output / total_tokens
    tag          eval.index         số thứ tự mẫu trong goldset
                 goldset.<cột>      cột thêm của goldset (vd goldset.nhom), lọc trên UI

Run eval có thêm tag gate_passed / gate_failed. Mọi metric của run (valid_json_rate,
accuracy, schema_valid, co_ly_do, latency_p50_ms...) vì vậy đều xem được trên tab GenAI:
cột của danh sách Evaluation runs, cột assessment của từng trace, và nút Compare (so
hai run theo từng câu cùng input), không cần mở results.json.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from skillops.evaluation.dataset import EvalCase, GoldsetLoader
from skillops.utils import LogManager

if TYPE_CHECKING:
    from skillops.agent import AgentResult
    from skillops.config import EvalConfig
    from skillops.evaluation.scorers import Scorer

log = LogManager().get_logger(__name__)


@dataclass
class _Pending:
    """Một mẫu đã chấm, chờ ghi assessment lên trace."""

    trace_id: str
    index: int
    case: EvalCase
    row: dict[str, Any]


@dataclass
class EvalTracing:
    """Bọc lời gọi agent trong span gốc và ghi điểm từng mẫu thành assessment.

    `enabled=False` (eval.trace: false): gọi agent trực tiếp, không trace / assessment.
    """

    ev: EvalConfig
    enabled: bool = True
    source_id: str = "skillops"
    pending: list[_Pending] = field(default_factory=list)

    # ---------- gọi agent ----------
    def invoke(self, agent: Any, case: EvalCase) -> tuple[AgentResult, str | None]:
        """agent.invoke trong span gốc `skill_agent` -> (kết quả, trace_id)."""
        if not self.enabled:
            return agent.invoke(case.inputs), None
        import mlflow
        from mlflow.entities import SpanType

        with mlflow.start_span(name="skill_agent", span_type=SpanType.AGENT) as span:
            span.set_inputs(self.span_inputs(case))
            result = agent.invoke(case.inputs)
            span.set_outputs(
                result.output if result.output is not None else result.value
            )
            trace_id = span.trace_id
        return result, trace_id

    def span_inputs(self, case: EvalCase) -> dict[str, Any]:
        """Input của span: {cột input: giá trị}; nhiều cột thì từng cột một khóa."""
        spec = self.ev.input_field
        if isinstance(spec, str):
            return {spec: case.inputs}
        try:
            data = json.loads(case.inputs)
        except ValueError:
            data = None
        return data if isinstance(data, dict) else {"inputs": case.inputs}

    # ---------- assessment ----------
    def add(self, trace_id: str | None, index: int, case: EvalCase, row: dict) -> None:
        """Ghi nhớ mẫu đã chấm; assessment được ghi một lượt ở flush()."""
        if self.enabled and trace_id:
            self.pending.append(_Pending(trace_id, index, case, row))

    def expectations(self, case: EvalCase) -> dict[str, Any]:
        """{tên: đáp án}: một cột -> tên cột (vd label); nhiều cột -> từng khóa."""
        if case.expected is None:
            return {}
        if getattr(case, "multi_expected", False) and isinstance(
            case.expected, Mapping
        ):
            return {k: v for k, v in case.expected.items() if v is not None}
        name = (
            self.ev.expected_field if isinstance(self.ev.expected_field, str) else None
        )
        return {name or "expected": case.expected}

    def trace_tags(self, item: _Pending) -> dict[str, str]:
        """eval.index + các cột goldset không phải input / đáp án (goldset.<cột>)."""
        used = set(GoldsetLoader.input_columns(self.ev.input_field))
        exp = self.ev.expected_field
        cols = GoldsetLoader.expected_columns(exp)
        used |= (
            set(cols.values()) if cols else ({exp} if isinstance(exp, str) else set())
        )
        tags = {"eval.index": str(item.index)}
        for k, v in item.case.row.items():
            if k not in used and v is not None and not isinstance(v, (dict, list)):
                tags[f"goldset.{k}"] = str(v)
        return tags

    @staticmethod
    def copy_token_usage(item: _Pending) -> None:
        """Token usage của trace (MLflow cộng từ các span model) -> dòng kết quả."""
        import mlflow

        trace = mlflow.get_trace(item.trace_id)
        usage = (trace.info.token_usage or {}) if trace is not None else {}
        for key in ("input_tokens", "output_tokens", "total_tokens"):
            if usage.get(key) is not None:
                item.row[key] = int(usage[key])

    def flush(self, scorers: list[Scorer]) -> int:
        """Ghi expectation + feedback (điểm, latency) lên từng trace -> số trace đã ghi.

        Lỗi (server cũ, trace chưa kịp lưu...) chỉ cảnh báo: run eval vẫn hợp lệ.
        """
        if not self.pending:
            return 0
        import mlflow
        from mlflow.entities import AssessmentSource, AssessmentSourceType
        from mlflow.exceptions import MlflowException

        source = AssessmentSource(
            source_type=AssessmentSourceType.CODE, source_id=self.source_id
        )
        done = 0
        try:
            mlflow.flush_trace_async_logging()
            for item in self.pending:
                for key, tag in self.trace_tags(item).items():
                    mlflow.set_trace_tag(item.trace_id, key, tag)
                for name, expected in self.expectations(item.case).items():
                    mlflow.log_expectation(
                        trace_id=item.trace_id, name=name, value=expected, source=source
                    )
                for scorer in scorers:
                    score = item.row.get(scorer.name)
                    if score is None:
                        continue
                    mlflow.log_feedback(
                        trace_id=item.trace_id,
                        name=scorer.name,
                        value=float(score),
                        rationale=item.row.get(f"{scorer.name}_rationale"),
                        source=source,
                    )
                if item.row.get("latency_ms") is not None:
                    mlflow.log_feedback(
                        trace_id=item.trace_id,
                        name="latency_ms",
                        value=float(item.row["latency_ms"]),
                        source=source,
                    )
                self.copy_token_usage(item)
                done += 1
        except (MlflowException, OSError, ValueError) as e:
            log.warning(
                "eval.assessment.failed",
                "Không ghi được điểm lên trace, eval vẫn hợp lệ",
                done=done,
                total=len(self.pending),
                error=str(e)[:200],
            )
        else:
            log.info(
                "eval.assessment.logged",
                "Đã ghi điểm từng mẫu lên trace",
                traces=done,
                scorers=[s.name for s in scorers],
            )
        self.pending.clear()
        return done
