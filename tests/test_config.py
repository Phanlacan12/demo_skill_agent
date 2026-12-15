"""ConfigLoader: nạp YAML, nội suy biến môi trường, kiểm lỗi config."""

import os

import pytest
from conftest import CONFIG, DEV

from skillops.config import (
    AGENT_TAG,
    OFFLINE_MODEL,
    AgentConfig,
    ApiConfig,
    ConfigLoader,
    EvalConfig,
    MlflowConfig,
    SkillConfig,
    SkillOpsConfig,
)

MINIMAL = {"skill": {"name": "x"}, "eval": {"dataset": "data/eval.jsonl"}}


def test_example_config_loads(cfg):
    """Config của ví dụ: giá trị trong YAML và giá trị nội suy từ môi trường."""
    assert cfg.skill == SkillConfig("phan-loai-van-ban", "prod")
    # nội suy từ biến môi trường của conftest
    assert cfg.mlflow.tracking_uri == "http://127.0.0.1:9"
    assert cfg.mlflow.experiment == "skill-phan-loai-van-ban"
    assert cfg.agent.model == OFFLINE_MODEL
    assert "văn thư" in cfg.agent.system_prompt
    assert cfg.root == DEV
    assert cfg.dataset_path == DEV / "data" / "eval.jsonl"
    assert cfg.eval.gate == {"accuracy": 0.70, "valid_json_rate": 1.0}
    assert cfg.eval.compare_metric == "accuracy"
    assert not hasattr(cfg, "api")  # đóng gói API là việc của người deploy
    assert cfg.config_file == CONFIG


def test_loader_is_singleton():
    """ConfigLoader dùng chung một instance."""
    assert ConfigLoader() is ConfigLoader()


def test_skill_uri_alias_and_version():
    """uri(): alias mặc định, alias khác, số version."""
    s = SkillConfig("phan-loai-van-ban")
    assert s.uri() == "skills:/phan-loai-van-ban@prod"
    assert s.uri("staging") == "skills:/phan-loai-van-ban@staging"
    assert s.uri(7) == "skills:/phan-loai-van-ban/7"
    assert s.uri("7") == "skills:/phan-loai-van-ban/7"


def test_interpolate(monkeypatch):
    """${VAR}, ${VAR:-mặc định}, nội suy trong chuỗi; thiếu biến -> lỗi."""
    monkeypatch.setenv("A_VAR", "1")
    monkeypatch.delenv("KHONG_CO", raising=False)
    data = {"x": ["${A_VAR}", "${KHONG_CO:-mặc định}", 3], "y": "a-${A_VAR}-b"}
    assert ConfigLoader().interpolate(data) == {
        "x": ["1", "mặc định", 3],
        "y": "a-1-b",
    }
    with pytest.raises(ValueError, match="KHONG_CO"):
        ConfigLoader().interpolate("${KHONG_CO}")


def test_env_changes_config(monkeypatch):
    """Biến môi trường đổi giá trị nội suy trong YAML."""
    monkeypatch.setenv("SKILL_MODEL", "anthropic:claude-sonnet-4-5")
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "http://mlflow:5000")
    cfg = ConfigLoader().load(CONFIG, env_file=False)
    assert cfg.agent.model == "anthropic:claude-sonnet-4-5"
    assert cfg.mlflow.tracking_uri == "http://mlflow:5000"


def test_overrides():
    """overrides ghi đè lồng nhau; with_overrides tạo bản sao."""
    overrides = {"skill": {"alias": "staging"}, "eval": {"gate": {"accuracy": 0.5}}}
    cfg = ConfigLoader().load(CONFIG, overrides=overrides, env_file=False)
    assert cfg.skill.uri() == "skills:/phan-loai-van-ban@staging"
    assert cfg.eval.gate == {"accuracy": 0.5, "valid_json_rate": 1.0}
    assert cfg.with_overrides(agent={"model": "x:y"}).agent.model == "x:y"


def test_config_path_from_env(monkeypatch):
    """Không truyền path: lấy SKILLOPS_CONFIG."""
    monkeypatch.setenv("SKILLOPS_CONFIG", str(CONFIG))
    assert ConfigLoader().load(env_file=False).skill.name == "phan-loai-van-ban"


def test_env_file_is_loaded(tmp_path, monkeypatch):
    """.env cạnh file YAML được nạp trước khi nội suy."""
    # đặt rồi xóa để monkeypatch dọn biến mà .env đặt sau test
    monkeypatch.setenv("TEN_SKILL_THU", "tam")
    monkeypatch.delenv("TEN_SKILL_THU")
    (tmp_path / ".env").write_text("TEN_SKILL_THU=tu-env\n", encoding="utf-8")
    (tmp_path / "skillops.yaml").write_text(
        "skill: {name: '${TEN_SKILL_THU}'}\neval: {dataset: data.jsonl}\n",
        encoding="utf-8",
    )
    assert ConfigLoader().load(tmp_path / "skillops.yaml").skill.name == "tu-env"


def test_minimal_config_defaults(tmp_path):
    """Config tối thiểu: các giá trị mặc định."""
    cfg = ConfigLoader().from_dict(MINIMAL, root=tmp_path)
    assert cfg.agent.model == OFFLINE_MODEL and cfg.agent.output == "json"
    assert cfg.skill.alias == "prod"
    assert cfg.dataset_path == tmp_path / "data" / "eval.jsonl"


@pytest.mark.parametrize(
    "data, match",
    [
        ({"eval": {"dataset": "d.jsonl"}}, "skill.name"),
        ({"skill": {"name": "x"}}, "eval.dataset"),
        ({**MINIMAL, "khac": {}}, "mục không hỗ trợ"),
        ({**MINIMAL, "agent": {"modle": "x"}}, "khóa không hỗ trợ"),
        ({**MINIMAL, "agent": {"output": "xml"}}, "agent.output"),
        ({**MINIMAL, "agent": ["x"]}, "phải là mapping"),
        (
            {**MINIMAL, "eval": {"dataset": "d", "scorers": [{"type": "la"}]}},
            "không hỗ trợ",
        ),
        ({**MINIMAL, "eval": {"dataset": "d", "gate": {"khong_co": 1}}}, "khong_co"),
        (
            {**MINIMAL, "eval": {"dataset": "d", "compare_metric": "khong_co"}},
            "compare_metric",
        ),
        ({**MINIMAL, "eval": {"dataset": "d", "input_field": []}}, "eval.input_field"),
        (
            {**MINIMAL, "eval": {"dataset": "d", "input_field": {"a": "b"}}},
            "eval.input_field",
        ),
        (
            {**MINIMAL, "eval": {"dataset": "d", "expected_field": [1]}},
            "eval.expected_field",
        ),
    ],
)
def test_invalid_config(data, match):
    """Lỗi config được báo sớm, có thông báo rõ."""
    with pytest.raises(ValueError, match=match):
        ConfigLoader().from_dict(data)


def test_missing_config_file(tmp_path):
    """File config không tồn tại -> FileNotFoundError."""
    with pytest.raises(FileNotFoundError):
        ConfigLoader().load(tmp_path / "khong-co.yaml", env_file=False)


def test_resolve_and_relpath(tmp_path):
    """Đường dẫn tương đối tính theo root."""
    cfg = SkillOpsConfig(
        skill=SkillConfig("x"), eval=EvalConfig(dataset="d.jsonl"), root=tmp_path
    )
    assert cfg.resolve("a/b") == tmp_path / "a" / "b"
    assert cfg.resolve("/tuyet/doi") == cfg.resolve("/tuyet/doi")
    assert cfg.relpath(tmp_path / "a" / "b") == "a/b"


def test_mlflow_apply_sets_env(monkeypatch):
    """apply() đặt biến môi trường của mlflow, bỏ giá trị rỗng."""
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "http://127.0.0.1:9")
    monkeypatch.delenv("MLFLOW_S3_ENDPOINT_URL", raising=False)
    env = {"MLFLOW_S3_ENDPOINT_URL": "http://s3:9000", "RONG": ""}
    MlflowConfig("http://127.0.0.1:9", env=env).apply()
    assert os.environ["MLFLOW_S3_ENDPOINT_URL"] == "http://s3:9000"
    assert "RONG" not in os.environ


def test_log_fields_have_no_secrets(cfg):
    """as_log_fields / repr không có giá trị bí mật."""
    assert set(cfg.as_log_fields()) == {"tracking_uri", "experiment", "skill", "model"}
    assert "AWS" not in repr(cfg)


def test_api_section_belongs_to_project():
    """Mục api trong config của skill -> lỗi chỉ sang file project."""
    with pytest.raises(ValueError, match="file project"):
        ConfigLoader().from_dict({**MINIMAL, "api": {"class": "x:Y"}})


def test_serving_for_dev_trial(cfg):
    """serving(): agent của dev, định danh A2A dev; cho `skillops --config S serve`."""
    serve = cfg.serving()
    assert serve.agent == cfg.agent and serve.api == ApiConfig()
    assert serve.skill == cfg.skill and serve.mlflow == cfg.mlflow
    assert serve.a2a.group == f"{cfg.skill.name}@0.0.0-dev"
    assert serve.as_log_fields()["agent"] == serve.a2a.group


def test_agent_tag_round_trip():
    """to_tag / from_tag: agent đã eval ghi vào tag rồi đọc lại; khóa lạ bỏ qua."""
    agent = AgentConfig(model="m", system_prompt="p", script_timeout_s=5)
    assert AgentConfig.from_tag(agent.to_tag()) == agent
    assert AgentConfig.from_tag('{"model": "m", "khac": 1}') == AgentConfig("m")
    with pytest.raises(ValueError, match=AGENT_TAG):
        AgentConfig.from_tag("[1]")


def test_no_deploy_section():
    """Config của skill không còn mục deploy: deploy vào đâu là việc của project."""
    with pytest.raises(ValueError, match="mục không hỗ trợ"):
        ConfigLoader().from_dict({**MINIMAL, "deploy": {"strategy": "canary"}})
    assert ConfigLoader().from_dict(MINIMAL).config_file is None


def test_eval_trace_flag(cfg):
    """eval.trace của ví dụ bật; chuỗi "false" từ ${VAR} đọc thành False."""
    assert cfg.eval.trace is True
    off = ConfigLoader().from_dict(
        {
            "skill": {"name": "x"},
            "eval": {"dataset": "data/eval.jsonl", "trace": "false"},
        }
    )
    assert off.eval.trace is False


def test_multi_column_fields():
    """input_field / expected_field nhiều cột; danh sách một phần tử = một cột."""
    ev = {
        "dataset": "d",
        "input_field": ["tieu_de", "noi_dung"],
        "expected_field": {"don_vi": "label", "do_khan": "muc_khan"},
    }
    cfg = ConfigLoader().from_dict({**MINIMAL, "eval": ev})
    assert cfg.eval.input_field == ("tieu_de", "noi_dung")
    assert cfg.eval.expected_field == {"don_vi": "label", "do_khan": "muc_khan"}
    one = ConfigLoader().from_dict(
        {
            **MINIMAL,
            "eval": {"dataset": "d", "input_field": ["text"], "expected_field": None},
        }
    )
    assert one.eval.input_field == "text" and one.eval.expected_field is None
