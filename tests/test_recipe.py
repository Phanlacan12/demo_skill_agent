"""RunRecipe: công thức eval ghi lên run MLflow (mlflow giả lập).

Eval của người phát triển skill không biết gì về API: phần đóng gói API thuộc file
project của người deploy (mô tả API: SkillAPIFactory.describe).
"""

from pathlib import Path

import mlflow
import pytest
from conftest import DEV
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
def service(serve_cfg, skill_dir):
    """SkillService của project dùng registry giả, để dựng API không cần MLflow."""
    v3 = VersionFactory.make(3, status="active")
    registry = FakeRegistry([v3], alias_version=3, pull_dir=skill_dir)
    return SkillService(serve_cfg, registry=registry)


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
        "accuracy": {"min": 0.70},
        "valid_json_rate": {"min": 1.0},
    }
    assert recipe["compare_metric"] == "accuracy"


def test_scorer_sources_only_user_code(cfg):
    """Chỉ lưu nguồn scorer tự viết, không lưu code của skillops."""
    ev = Evaluator(cfg)
    assert RunRecipe().scorer_sources(ev.scorers) == [DEV / "phan_loai_scorers.py"]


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


def test_describe_api(serve_cfg, service):
    """Mô tả API mà project đóng gói: lớp, route, OpenAPI request / response."""
    spec = SkillAPIFactory().describe(serve_cfg)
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


def test_log_writes_recipe_and_dataset_only(cfg, calls):
    """log ghi eval/recipe.json, nguồn scorer, goldset, params; không có api/."""
    ev = Evaluator(cfg)
    RunRecipe().log(cfg, ev.scorers, ev.gate)
    assert set(calls.dicts) == {"eval/recipe.json"}
    assert ("eval/scorers", "phan_loai_scorers.py") in calls.artifacts
    assert ("eval/dataset", "eval.jsonl") in calls.artifacts
    assert not [a for a in calls.artifacts if a[0].startswith("api")]
    assert calls.inputs == [("eval.jsonl", "eval")]
    assert calls.params["eval_input_field"] == "text"
    assert not [k for k in calls.params if k.startswith("api")]


def test_log_dataset_can_be_disabled(cfg, calls):
    """eval.log_dataset=false: không lưu goldset."""
    no_data = cfg.with_overrides(eval={"log_dataset": False})
    ev = Evaluator(no_data)
    RunRecipe().log(no_data, ev.scorers, ev.gate)
    assert not [a for a in calls.artifacts if a[0] == "eval/dataset"]
    assert calls.inputs == []


# ---------- evaluation dataset (tab Datasets của experiment) ----------
class FakeEvalDataset:
    """EvaluationDataset giả: ghi lại bản ghi được merge."""

    def __init__(self, name, experiment_ids):
        """Dataset rỗng."""
        self.name, self.experiment_ids, self.dataset_id = name, experiment_ids, "d-1"
        self.records = []

    def merge_records(self, records):
        """Thêm bản ghi."""
        self.records.extend(records)
        return self


class FakeGenaiDatasets:
    """mlflow.genai.datasets giả: search / create / add_dataset_to_experiments."""

    def __init__(self):
        """Chưa có dataset nào."""
        self.store, self.added = {}, []

    def search_datasets(self, filter_string=None, max_results=None, **_):
        """Tìm theo `name = '...'`."""
        name = filter_string.split("'")[1]
        return [self.store[name]] if name in self.store else []

    def create_dataset(self, name, experiment_id, tags=None):
        """Tạo dataset gắn với experiment."""
        self.store[name] = FakeEvalDataset(name, [experiment_id])
        return self.store[name]

    def add_dataset_to_experiments(self, dataset_id, experiment_ids):
        """Gắn thêm experiment."""
        self.added.append((dataset_id, experiment_ids))


@pytest.fixture
def genai(monkeypatch):
    """Run đang mở ở experiment 7 + mlflow.genai.datasets giả, ghi lại tag của run."""
    from types import SimpleNamespace

    import mlflow.genai.datasets as gd

    fake, tags = FakeGenaiDatasets(), {}
    for name in ("search_datasets", "create_dataset", "add_dataset_to_experiments"):
        monkeypatch.setattr(gd, name, getattr(fake, name))
    run = SimpleNamespace(info=SimpleNamespace(experiment_id="7"))
    monkeypatch.setattr(mlflow, "active_run", lambda: run)
    monkeypatch.setattr(mlflow, "set_tags", tags.update)
    fake.tags = tags
    return fake


def test_goldset_records(cfg):
    """Mỗi dòng: inputs = cột text, expectations = cột label, tags = cột nhom."""
    records = RunRecipe.goldset_records(cfg)
    assert len(records) == 17
    first = records[0]
    assert set(first) == {"inputs", "expectations", "tags"}
    assert list(first["inputs"]) == ["text"] and list(first["expectations"]) == [
        "label"
    ]
    assert first["tags"] == {"nhom": "co-tu-khoa"}


def test_goldset_records_multi_columns(cfg, tmp_path):
    """Nhiều cột input / đáp án (mapping): khóa expectations theo khóa đầu ra."""
    gold = tmp_path / "g.jsonl"
    gold.write_text(
        '{"a": "x", "b": "y", "label": "L", "khan": null, "nhom": "n"}\n', "utf-8"
    )
    multi = cfg.with_overrides(
        eval={
            "dataset": str(gold),
            "input_field": ["a", "b"],
            "expected_field": {"don_vi": "label", "do_khan": "khan"},
        }
    )
    (rec,) = RunRecipe.goldset_records(multi)
    assert rec == {
        "inputs": {"a": "x", "b": "y"},
        "expectations": {"don_vi": "L"},
        "tags": {"nhom": "n"},
    }


def test_register_eval_dataset_creates_once(cfg, genai):
    """Lần đầu tạo dataset + merge 17 bản ghi; lần sau cùng goldset thì dùng lại."""
    name = RunRecipe.eval_dataset_name(cfg)
    assert name.startswith("phan-loai-van-ban-eval-") and len(name.split("-")[-1]) == 8
    assert RunRecipe().register_eval_dataset(cfg).dataset_id == "d-1"
    assert len(genai.store[name].records) == 17
    assert genai.tags == {"eval_dataset_id": "d-1", "eval_dataset": name}
    genai.store[name].experiment_ids = ["1"]  # dataset đã có ở experiment khác
    assert RunRecipe().register_eval_dataset(cfg).dataset_id == "d-1"
    assert len(genai.store[name].records) == 17  # không merge lại
    assert genai.added == [("d-1", ["7"])]


def test_register_eval_dataset_failure_does_not_break_eval(cfg, genai, monkeypatch):
    """Server không hỗ trợ: cảnh báo, trả None, không ném lỗi."""
    from mlflow.exceptions import MlflowException

    def boom(**_):
        raise MlflowException("not supported")

    monkeypatch.setattr(genai, "search_datasets", boom)
    import mlflow.genai.datasets as gd

    monkeypatch.setattr(gd, "search_datasets", boom)
    assert RunRecipe().register_eval_dataset(cfg) is None


def test_register_eval_dataset_needs_active_run(cfg, monkeypatch):
    """Không có run đang mở: không làm gì."""
    monkeypatch.setattr(mlflow, "active_run", lambda: None)
    assert RunRecipe().register_eval_dataset(cfg) is None


def test_log_dataset_links_eval_dataset(cfg, calls, genai, monkeypatch):
    """Đăng ký được: run log cả bảng pandas (Model training) lẫn evaluation dataset."""
    linked = []
    monkeypatch.setattr(RunRecipe, "link_eval_dataset", staticmethod(linked.append))
    RunRecipe().log_dataset(cfg)
    assert ("eval/dataset", "eval.jsonl") in calls.artifacts
    assert [d.dataset_id for d in linked] == ["d-1"]
    assert calls.inputs == [("eval.jsonl", "eval")]
