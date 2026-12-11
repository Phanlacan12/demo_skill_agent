"""ConfigLoader: nạp YAML, nội suy biến môi trường, kiểm lỗi config."""

import os

import pytest
from conftest import CONFIG, EXAMPLE

from skillops.config import (
    OFFLINE_MODEL,
    ConfigLoader,
    DeployConfig,
    EvalConfig,
    MlflowConfig,
    RolloutStrategy,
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
    assert cfg.root == EXAMPLE
    assert cfg.dataset_path == EXAMPLE / "data" / "eval.jsonl"
    assert cfg.eval.gate == {"accuracy": 0.85, "valid_json_rate": 1.0}
    assert cfg.eval.compare_metric == "accuracy"
    assert cfg.api.cls == "classify_api:ClassifyAPI" and cfg.api.port == 8000
    assert cfg.config_file == CONFIG
    assert cfg.deploy.redis_url == "redis://127.0.0.1:9/0"
    assert cfg.deploy.strategy == RolloutStrategy.BLUEGREEN
    assert cfg.deploy.api_port_range == (8101, 8199)
    assert cfg.deploy.canary.steps == (10, 50, 100)
    assert cfg.deploy.canary.step_interval_s == 30.0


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
    assert cfg.api.cls is None and cfg.skill.alias == "prod"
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


def test_deploy_defaults():
    """Không có mục deploy: giá trị mặc định."""
    cfg = ConfigLoader().from_dict(MINIMAL)
    assert cfg.deploy == DeployConfig()
    assert cfg.config_file is None


def test_deploy_from_strings():
    """Giá trị nội suy từ ${VAR} là chuỗi: được chuyển kiểu."""
    data = {
        **MINIMAL,
        "deploy": {
            "strategy": "CANARY",
            "gateway_port": "9000",
            "api_port_range": "9101-9109",
            "canary": {"steps": "5, 25", "step_interval_s": "2", "min_requests": "3"},
            "smoke_samples": "1",
        },
    }
    dep = ConfigLoader().from_dict(data).deploy
    assert dep.strategy == RolloutStrategy.CANARY and dep.gateway_port == 9000
    assert dep.api_port_range == (9101, 9109)
    assert dep.canary.steps == (5, 25, 100) and dep.canary.min_requests == 3
    assert dep.canary.step_interval_s == 2.0 and dep.smoke_samples == 1


@pytest.mark.parametrize(
    "raw, steps",
    [("10,50,100", (10, 50, 100)), (" 5, 25 ", (5, 25, 100)), ([100], (100,))],
)
def test_canary_steps(raw, steps):
    """canary.steps tăng dần, bước cuối luôn là 100."""
    assert ConfigLoader.canary_steps(raw) == steps


@pytest.mark.parametrize("raw", ["", "50,10", "0,50", "10,150", "10,10,100"])
def test_canary_steps_invalid(raw):
    """Bước không tăng dần / ngoài (0, 100] -> ValueError."""
    with pytest.raises(ValueError, match="canary.steps"):
        ConfigLoader.canary_steps(raw)


@pytest.mark.parametrize(
    "raw, ports",
    [("8101-8199", (8101, 8199)), ([9000, 9001], (9000, 9001)), (8101, (8101, 8101))],
)
def test_port_range(raw, ports):
    """api_port_range dạng `đầu-cuối`, list, hoặc một cổng."""
    assert ConfigLoader.port_range(raw) == ports


@pytest.mark.parametrize(
    "deploy, match",
    [
        ({"strategy": "rolling"}, "deploy.strategy"),
        ({"api_port_range": "9000-8000"}, "api_port_range"),
        ({"khong_co": 1}, "khóa không hỗ trợ"),
        ({"canary": {"buoc": [10]}}, "deploy.canary"),
    ],
)
def test_invalid_deploy(deploy, match):
    """Lỗi trong mục deploy được báo lúc nạp config."""
    with pytest.raises(ValueError, match=match):
        ConfigLoader().from_dict({**MINIMAL, "deploy": deploy})
