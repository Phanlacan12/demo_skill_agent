"""Ghi "công thức" của một lần chấm lên run MLflow: chấm thế nào, API dựng thế nào.

Mỗi run eval có thêm (ngoài params / metrics / eval/results.json / logs/eval.log):

    eval/recipe.json      goldset, agent, từng scorer (lớp + tham số), gate
    eval/scorers/*.py     mã nguồn scorer tự viết (custom / callable)
    eval/dataset/<file>   bản sao goldset + mục Datasets của run (eval.log_dataset)
    api/spec.json         lớp API, route, invoke_path, schema request / response
    api/openapi.json      OpenAPI đầy đủ của app (dựng app, không chạy server)
    api/src/*.py          mã nguồn lớp API tùy biến (api.class)

Nhờ đó xem lại được một run đã chấm theo cách nào, trên bộ dữ liệu nào, và skill
được phục vụ qua API ra sao, kể cả khi config / code đã đổi sau đó.
"""

from __future__ import annotations

import inspect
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
    """Singleton: dựng và ghi công thức chấm + mô tả API lên run MLflow đang mở."""

    # mã nguồn của các module này đã có trong gói cài đặt, không cần lưu kèm
    SKIP_MODULES: ClassVar[tuple[str, ...]] = ("skillops", "mlflow")
    # lỗi khi dựng mô tả API chỉ bỏ qua phần API, không làm hỏng lần chấm
    API_ERRORS: ClassVar[tuple[type[Exception], ...]] = (
        ImportError,
        AttributeError,
        LookupError,
        TypeError,
        ValueError,
    )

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
                "input_field": ev.input_field,
                "expected_field": ev.expected_field,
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

    def api_spec(self, cfg: SkillOpsConfig) -> dict[str, Any] | None:
        """Mô tả API từ config; thiếu extra [api] hoặc api.class lỗi -> None."""
        try:
            from skillops.api import SkillAPIFactory

            return SkillAPIFactory().describe(cfg)
        except self.API_ERRORS as e:
            log.warning(
                "eval.api_spec.skipped",
                "Không mô tả được API, run không có phần api/",
                api_class=cfg.api.cls,
                error=str(e),
            )
            return None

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
            "eval_input_field": cfg.eval.input_field,
            "eval_expected_field": str(cfg.eval.expected_field),
            "compare_metric": str(cfg.eval.compare_metric),
            "agent_output": cfg.agent.output,
        }
        api = self.api_spec(cfg)
        if api is not None:
            openapi = api.pop("openapi")
            mlflow.log_dict(api, "api/spec.json")
            mlflow.log_dict(openapi, "api/openapi.json")
            if api["source"]:
                mlflow.log_artifact(api["source"], "api/src")
            params |= {"api_class": api["class"], "api_invoke_path": api["invoke_path"]}
        mlflow.log_params(params)
        log.debug(
            "eval.recipe.logged",
            "Đã ghi công thức chấm và mô tả API",
            scorers=len(scorers),
            api=api is not None,
        )

    @staticmethod
    def log_dataset(cfg: SkillOpsConfig) -> None:
        """Bản sao goldset (eval/dataset/) và mục Datasets của run (log_input)."""
        import mlflow
        import pandas as pd
        from mlflow.data.pandas_dataset import from_pandas

        path = cfg.dataset_path
        mlflow.log_artifact(str(path), "eval/dataset")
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
                targets=target if target in df.columns else None,
            )
        mlflow.log_input(dataset, context="eval")
