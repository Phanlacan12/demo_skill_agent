"""Ghi "công thức" của một lần eval lên run MLflow: eval thế nào, trên dữ liệu nào.

Mỗi run eval có thêm (ngoài params / metrics / eval/results.json / logs/eval.log):

    eval/recipe.json      goldset, agent, từng scorer (lớp + tham số), gate
    eval/scorers/*.py     mã nguồn scorer tự viết (custom / callable)
    eval/dataset/<file>   bản sao goldset + mục Datasets của run (eval.log_dataset);
                          `skillops deploy` lấy vài câu đầu để smoke test
    evaluation dataset    goldset đăng ký vào tab Datasets (GenAI) của experiment,
                          mỗi dòng một bản ghi inputs / expectations / tags; tên
                          `<skill>-<file>-<digest>`, run mang tag eval_dataset_id

Nhờ đó xem lại được một run đã eval theo cách nào, trên bộ dữ liệu nào, kể cả khi
config / code đã đổi sau đó. API không nằm ở đây: đóng gói API là việc của người
deploy (file project), không thuộc lần eval.
"""

from __future__ import annotations

import inspect
import math
import warnings
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

from skillops.evaluation.dataset import GoldsetLoader
from skillops.evaluation.scorers import CallableScorer, MlflowScorer, Scorer
from skillops.utils import LogManager, Singleton

if TYPE_CHECKING:
    from skillops.config import SkillOpsConfig
    from skillops.evaluation.gate import Gate

log = LogManager().get_logger(__name__)


class RunRecipe(metaclass=Singleton):
    """Singleton: dựng và ghi công thức eval lên run MLflow đang mở."""

    # mã nguồn của các module này đã có trong gói cài đặt, không cần lưu kèm
    SKIP_MODULES: ClassVar[tuple[str, ...]] = ("skillops", "mlflow")

    # ---------- dựng dữ liệu (không cần MLflow) ----------
    def eval_recipe(
        self, cfg: SkillOpsConfig, scorers: list[Scorer], gate: Gate
    ) -> dict[str, Any]:
        """Cách chấm: goldset, agent, scorer, gate."""
        ev, agent, dataset = cfg.eval, cfg.agent, cfg.dataset_path
        return {
            "dataset": {
                "path": cfg.relpath(dataset),
                "digest": GoldsetLoader.digest(dataset),
                "input_field": self.plain(ev.input_field),
                "expected_field": self.plain(ev.expected_field),
            },
            "agent": {
                "model": agent.model,
                "system_prompt": agent.system_prompt,
                "script_timeout_s": agent.script_timeout_s,
                "output": agent.output,
            },
            "scorers": [self.scorer_info(s) for s in scorers],
            "scorer_specs": self.jsonable(list(ev.scorers)),
            "gate": gate.as_dict(),
            "compare_metric": ev.compare_metric,
        }

    def scorer_info(self, scorer: Scorer) -> dict[str, Any]:
        """Tên metric, lớp, tham số và file nguồn (nếu tự viết) của một scorer."""
        source = self.source_of(scorer)
        params = {
            k: self.jsonable(v)
            for k, v in vars(scorer).items()
            if not k.startswith("_") and k != "name"
        }
        return {
            "name": scorer.name,
            "class": self.qualname(type(scorer)),
            "params": params,
            "source": source.name if source else None,
        }

    def scorer_sources(self, scorers: list[Scorer]) -> list[Path]:
        """File nguồn của các scorer tự viết, không trùng."""
        found = [self.source_of(s) for s in scorers]
        return sorted({p for p in found if p is not None})

    @classmethod
    def source_of(cls, scorer: Scorer) -> Path | None:
        """File chứa code chấm thật của scorer, None nếu thuộc skillops / mlflow."""
        if isinstance(scorer, CallableScorer):
            target: Any = scorer.fn
        elif isinstance(scorer, MlflowScorer):
            target = scorer.scorer
        else:
            target = type(scorer)
        if not (inspect.isclass(target) or inspect.isfunction(target)):
            target = type(target)
        module = getattr(target, "__module__", "") or ""
        if module.split(".")[0] in cls.SKIP_MODULES:
            return None
        try:
            path = inspect.getsourcefile(target)
        except TypeError:
            return None
        return Path(path) if path else None

    @staticmethod
    def qualname(obj: Any) -> str:
        """ "module:QualName" của lớp / hàm."""
        return f"{obj.__module__}:{obj.__qualname__}"

    @classmethod
    def jsonable(cls, value: Any) -> Any:
        """Giá trị ghi được ra JSON: hàm / lớp thành "module:tên", khác thành repr."""
        if isinstance(value, (str, int, float, bool)) or value is None:
            return value
        if isinstance(value, Path):
            return str(value)
        if isinstance(value, dict):
            return {str(k): cls.jsonable(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [cls.jsonable(v) for v in value]
        if inspect.isclass(value) or inspect.isfunction(value):
            return cls.qualname(value)
        return repr(value)

    # ---------- ghi lên run ----------
    def log(self, cfg: SkillOpsConfig, scorers: list[Scorer], gate: Gate) -> None:
        """Ghi công thức chấm, goldset và mô tả API lên run MLflow đang mở."""
        import mlflow

        recipe = self.eval_recipe(cfg, scorers, gate)
        mlflow.log_dict(recipe, "eval/recipe.json")
        for path in self.scorer_sources(scorers):
            mlflow.log_artifact(str(path), "eval/scorers")
        if cfg.eval.log_dataset:
            self.log_dataset(cfg)
        params = {
            "eval_input_field": GoldsetLoader.field_param(cfg.eval.input_field),
            "eval_expected_field": GoldsetLoader.field_param(cfg.eval.expected_field),
            "compare_metric": str(cfg.eval.compare_metric),
            "agent_output": cfg.agent.output,
        }
        mlflow.log_params(params)
        log.debug("eval.recipe.logged", "Đã ghi công thức eval", scorers=len(scorers))

    @staticmethod
    def plain(spec: Any) -> Any:
        """Tên cột / nhiều cột cho recipe.json: tuple -> list, mapping -> dict."""
        if isinstance(spec, tuple):
            return list(spec)
        return dict(spec) if hasattr(spec, "items") else spec

    def log_dataset(self, cfg: SkillOpsConfig) -> None:
        """Bản sao goldset + goldset làm input của run, cho cả hai chế độ của MLflow UI.

        - Model training: bảng pandas `eval.jsonl` (cột Dataset của danh sách run, mục
          Datasets của run), như trước.
        - GenAI: evaluation dataset (tab Datasets của experiment), cũng ghi làm input
          của run (giống mlflow.genai.evaluate) để Evaluation runs link sang dataset.
        """
        import mlflow

        mlflow.log_artifact(str(cfg.dataset_path), "eval/dataset")
        self.log_run_dataset(cfg)
        ds = self.register_eval_dataset(cfg)
        if ds is not None:
            self.link_eval_dataset(ds)

    @staticmethod
    def link_eval_dataset(ds: Any) -> None:
        """Ghi evaluation dataset làm input (context eval) của run đang mở."""
        import mlflow
        from mlflow.entities import DatasetInput, InputTag
        from mlflow.tracking import MlflowClient

        run = mlflow.active_run()
        if run is None:
            return
        dataset_input = DatasetInput(
            dataset=ds._to_mlflow_entity(),
            tags=[InputTag(key="mlflow.data.context", value="eval")],
        )
        MlflowClient().log_inputs(run_id=run.info.run_id, datasets=[dataset_input])

    # ---------- evaluation dataset (tab Datasets của experiment, GenAI) ----------
    @staticmethod
    def eval_dataset_name(cfg: SkillOpsConfig) -> str:
        """`<skill>-<file goldset>-<8 ký tự digest>`: goldset đổi là dataset mới."""
        path = cfg.dataset_path
        return f"{cfg.skill.name}-{path.stem}-{GoldsetLoader.digest(path)[:8]}"

    @classmethod
    def goldset_records(cls, cfg: SkillOpsConfig) -> list[dict[str, Any]]:
        """Mỗi dòng goldset -> {inputs, expectations, tags} của evaluation dataset.

        inputs: (các) cột input_field; expectations: (các) cột expected_field (khóa như
        đáp án mà scorer thấy); tags: các cột còn lại (vd nhom), dạng chuỗi.
        """
        ev = cfg.eval
        in_cols = GoldsetLoader.input_columns(ev.input_field)
        exp_cols = GoldsetLoader.expected_columns(ev.expected_field)
        if exp_cols is None and isinstance(ev.expected_field, str):
            exp_cols = {ev.expected_field: ev.expected_field}
        exp_cols = exp_cols or {}
        used = set(in_cols) | set(exp_cols.values())
        records = []
        for row in GoldsetLoader().read_rows(cfg.dataset_path):
            rec: dict[str, Any] = {
                "inputs": {c: cls.plain_value(row.get(c)) for c in in_cols}
            }
            expectations = {
                k: cls.plain_value(row.get(c))
                for k, c in exp_cols.items()
                if cls.plain_value(row.get(c)) is not None
            }
            tags = {
                k: str(cls.plain_value(v))
                for k, v in row.items()
                if k not in used and cls.plain_value(v) is not None
            }
            if expectations:
                rec["expectations"] = expectations
            if tags:
                rec["tags"] = tags
            records.append(rec)
        return records

    @staticmethod
    def plain_value(value: Any) -> Any:
        """Giá trị JSON thuần: số numpy -> Python, ô trống (None / NaN) -> None."""
        if hasattr(value, "item") and not isinstance(value, (str, bytes)):
            value = value.item()
        if value is None or (isinstance(value, float) and math.isnan(value)):
            return None
        return value

    def register_eval_dataset(self, cfg: SkillOpsConfig) -> Any | None:
        """Đăng ký goldset thành evaluation dataset của experiment (tab Datasets).

        Đã có dataset cùng tên (cùng goldset) thì dùng lại, chỉ gắn thêm experiment nếu
        thiếu. Ghi tag eval_dataset_id lên run. Không có run đang mở hoặc server
        không hỗ trợ: cảnh báo rồi bỏ qua, không làm hỏng lần eval.
        Trả về EvaluationDataset hoặc None.
        """
        import mlflow
        from mlflow.exceptions import MlflowException

        run = mlflow.active_run()
        if run is None:
            return None
        name = self.eval_dataset_name(cfg)
        exp_id = run.info.experiment_id
        try:
            from mlflow.genai import datasets as gd

            found = gd.search_datasets(filter_string=f"name = '{name}'", max_results=1)
            if found:
                ds = found[0]
                if exp_id not in (ds.experiment_ids or []):
                    gd.add_dataset_to_experiments(ds.dataset_id, [exp_id])
                created = False
            else:
                ds = gd.create_dataset(
                    name=name,
                    experiment_id=exp_id,
                    tags={
                        "skill": cfg.skill.name,
                        "goldset": cfg.relpath(cfg.dataset_path),
                        "goldset_digest": GoldsetLoader.digest(cfg.dataset_path),
                    },
                )
                ds.merge_records(self.goldset_records(cfg))
                created = True
            mlflow.set_tags({"eval_dataset_id": ds.dataset_id, "eval_dataset": name})
        except (MlflowException, ImportError, OSError, ValueError) as e:
            log.warning(
                "eval.dataset.register_failed",
                "Không đăng ký được evaluation dataset, eval vẫn tiếp tục",
                dataset=name,
                error=str(e)[:200],
            )
            return None
        log.info(
            "eval.dataset.registered",
            "Goldset đã có trong tab Datasets của experiment",
            dataset=name,
            dataset_id=ds.dataset_id,
            created=created,
        )
        return ds

    # ---------- bản sao goldset + mục Datasets của run ----------
    @staticmethod
    def log_run_dataset(cfg: SkillOpsConfig) -> None:
        """Goldset dạng bảng pandas làm input của run (khi không có eval dataset)."""
        import mlflow
        import pandas as pd
        from mlflow.data.pandas_dataset import from_pandas

        path = cfg.dataset_path
        df = pd.DataFrame(GoldsetLoader().read_rows(path))
        target = cfg.eval.expected_field
        with warnings.catch_warnings():
            # mlflow 3.18 đăng ký nguồn local hai lần nên đường dẫn nào cũng bị cảnh
            # báo "interpreted in multiple ways"; cả hai đều là cùng một loại nguồn
            warnings.filterwarnings(
                "ignore", message=".*interpreted in multiple ways", category=UserWarning
            )
            dataset = from_pandas(
                df,
                source=str(path),
                name=path.name,
                # Datasets của MLflow chỉ nhận một cột target: nhiều cột thì bỏ trống
                targets=(
                    target if isinstance(target, str) and target in df.columns else None
                ),
            )
        mlflow.log_input(dataset, context="eval")
