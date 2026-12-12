"""RunRecipe: công thức chấm và mô tả API ghi lên run MLflow (mlflow giả lập)."""

from pathlib import Path

import mlflow
import pytest
from conftest import EXAMPLE
from fakes import FakeRegistry, VersionFactory

from skillops.api import SkillAPIFactory
from skillops.evaluation import CallableScorer, Evaluator, RunRecipe, ValidJson
from skillops.service import SkillService


class MlflowCalls:
    """Ghi lại các lời gọi log_* thay cho mlflow thật."""

    def __init__(self):
        """Chưa có lời gọi nào."""
        self.dicts, self.artifacts, self.params, self.inputs = {}, [], {}, []

    def log_dict(self, data, path):
        """mlflow.log_dict."""
        self.dicts[path] = data

    def log_artifact(self, path, artifact_path=None):
        """mlflow.log_artifact."""
        self.artifacts.append((artifact_path, Path(path).name))

    def log_params(self, params):
        """mlflow.log_params."""
        self.params.update(params)

    def log_input(self, dataset, context=None):
        """mlflow.log_input."""
        self.inputs.append((dataset.name, context))


@pytest.fixture
def calls(monkeypatch):
    """Thay các hàm log của mlflow bằng bản ghi lại."""
    rec = MlflowCalls()
    for name in ("log_dict", "log_artifact", "log_params", "log_input"):
        monkeypatch.setattr(mlflow, name, getattr(rec, name))
    return rec


@pytest.fixture
def service(cfg, skill_dir):
    """SkillService dùng registry giả, để dựng API không cần MLflow."""
    v3 = VersionFactory.make(3, status="active")
    registry = FakeRegistry([v3], alias_version=3, pull_dir=skill_dir)
    return SkillService(cfg, registry=registry)


def test_eval_recipe(cfg):
    """Công thức chấm: goldset, agent, scorer (lớp + tham số + nguồn), gate."""
    ev = Evaluator(cfg)
    recipe = RunRecipe().eval_recipe(cfg, ev.scorers, ev.gate)
    assert recipe["dataset"]["path"] == "data/eval.jsonl"
    assert len(recipe["dataset"]["digest"]) == 64
    assert recipe["dataset"]["expected_field"] == "label"
    assert "văn thư" in recipe["agent"]["system_prompt"]
    by_name = {s["name"]: s for s in recipe["scorers"]}
    assert set(by_name) == {"valid_json_rate", "accuracy", "schema_valid", "co_ly_do"}
    assert by_name["accuracy"]["class"] == "skillops.evaluation.scorers:ExactMatch"
    assert by_name["accuracy"]["params"]["output_key"] == "don_vi"
    assert by_name["co_ly_do"]["source"] == "phan_loai_scorers.py"
    assert by_name["valid_json_rate"]["source"] is None
    assert recipe["gate"] == {
        "accuracy": {"min": 0.85},
        "valid_json_rate": {"min": 1.0},
    }
    assert recipe["compare_metric"] == "accuracy"


def test_scorer_sources_only_user_code(cfg):
    """Chỉ lưu nguồn scorer tự viết, không lưu code của skillops."""
    ev = Evaluator(cfg)
    assert RunRecipe().scorer_sources(ev.scorers) == [EXAMPLE / "phan_loai_scorers.py"]


def test_callable_scorer_source():
    """CallableScorer: nguồn là file chứa hàm."""

    def dung(_output, _expected, _case):
        """Luôn đúng."""
        return True

    assert RunRecipe.source_of(CallableScorer(dung)) == Path(__file__)
    assert RunRecipe.source_of(ValidJson()) is None


@pytest.mark.parametrize(
    "raw, expected",
    [
        ({"a": (1, Path("x"))}, {"a": [1, "x"]}),
        (ValidJson, "skillops.evaluation.scorers:ValidJson"),
        (None, None),
    ],
)
def test_jsonable(raw, expected):
    """Tuple thành list, Path thành chuỗi, lớp thành "module:tên"."""
    assert RunRecipe.jsonable(raw) == expected


def test_describe_api(cfg, service):
    """Mô tả API của ví dụ: lớp, route, OpenAPI có schema request / response."""
    spec = SkillAPIFactory().describe(cfg)
    assert spec["class"] == "classify_api:ClassifyAPI"
    assert spec["base"] == "skillops.api:SkillAPI"
    assert Path(spec["source"]).name == "classify_api.py"
    assert spec["invoke_path"] == "/v1/classify"
    paths = [r["path"] for r in spec["routes"]]
    assert paths == ["/admin/reload", "/health", "/v1/classify"]
    schemas = spec["openapi"]["components"]["schemas"]
    assert (
        "ClassifyResponse" in schemas
        and "text" in schemas["InvokeRequest"]["properties"]
    )
    assert service.registry.calls == []  # chỉ dựng app, không pull skill


def test_api_spec_skipped_on_bad_class(cfg):
    """api.class sai: không mô tả được API nhưng không làm hỏng lần chấm."""
    bad = cfg.with_overrides(api={"cls": "json:dumps"})
    assert RunRecipe().api_spec(bad) is None


def test_log_writes_recipe_dataset_and_api(cfg, service, calls):
    """log ghi eval/recipe.json, nguồn scorer, goldset, api/ và params."""
    assert service is SkillService(cfg)
    ev = Evaluator(cfg)
    RunRecipe().log(cfg, ev.scorers, ev.gate)
    assert {"eval/recipe.json", "api/spec.json", "api/openapi.json"} <= set(calls.dicts)
    assert "openapi" not in calls.dicts["api/spec.json"]
    assert ("eval/scorers", "phan_loai_scorers.py") in calls.artifacts
    assert ("eval/dataset", "eval.jsonl") in calls.artifacts
    assert ("api/src", "classify_api.py") in calls.artifacts
    assert calls.inputs == [("eval.jsonl", "eval")]
    assert calls.params["api_class"] == "classify_api:ClassifyAPI"
    assert calls.params["api_invoke_path"] == "/v1/classify"
    assert calls.params["eval_input_field"] == "text"


def test_log_dataset_can_be_disabled(cfg, service, calls):
    """eval.log_dataset=false: không lưu goldset."""
    no_data = cfg.with_overrides(eval={"log_dataset": False})
    SkillService.reset()
    SkillService(no_data, registry=service.registry)
    ev = Evaluator(no_data)
    RunRecipe().log(no_data, ev.scorers, ev.gate)
    assert not [a for a in calls.artifacts if a[0] == "eval/dataset"]
    assert calls.inputs == []
