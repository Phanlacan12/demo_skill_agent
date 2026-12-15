"""ProjectLoader: config của project (người deploy), mỗi project một gateway."""

import pytest
from conftest import A2A_KEY, GROUP, PROJECT, PROJECTS, SKILL

from skillops.config import A2AConfig, SkillConfig
from skillops.deploy.project import (
    CanaryConfig,
    GatewayConfig,
    ProjectConfig,
    ProjectLoader,
    RolloutStrategy,
    SkillPackaging,
)

MINIMAL = {"project": "p1"}


def test_example_project_loads(project):
    """Project ví dụ: giá trị trong YAML và giá trị nội suy từ môi trường."""
    assert project.project == "van-thu"
    assert project.redis_url == "redis://127.0.0.1:9/0"  # REDIS_URL của conftest
    assert project.gateway == GatewayConfig("0.0.0.0", 8000, "http://gw.test:8000")
    assert project.gateway_url == "http://localhost:8000"
    assert project.public_url == "http://gw.test:8000"  # GATEWAY_PUBLIC_URL
    assert project.api_port_range == (8101, 8199)
    assert project.rollout.strategy == RolloutStrategy.BLUEGREEN
    assert project.rollout.canary.steps == (10, 50, 100)
    assert project.rollout.canary.step_interval_s == 30.0
    assert project.root == PROJECTS and project.config_file == PROJECT
    assert project.log_path == PROJECTS / "logs"
    assert project.mlflow.tracking_uri == "http://127.0.0.1:9"
    assert project.as_log_fields() == {
        "project": "van-thu",
        "gateway": "http://localhost:8000",
        "tracking_uri": "http://127.0.0.1:9",
    }
    pkg = project.packaging(SKILL)
    assert pkg.alias == "prod"
    assert pkg.a2a == A2AConfig(
        agent_code=SKILL,
        agent_version="1.0.0",
        max_active_tasks=2,
        api_keys=(A2A_KEY,),  # A2A_KEY_OLD trống: bỏ
        private_key_file="khoa/agent-llm.pem",
    )
    assert project.group(SKILL) == GROUP


def test_serve_config_from_project(project):
    """ServeConfig dựng từ project: định danh A2A của project, agent đã eval."""
    serve = project.serve_config(SKILL)
    assert serve.skill == SkillConfig(SKILL, "prod")
    assert serve.agent is None
    assert serve.a2a.group == GROUP
    assert serve.a2a.public_url == f"http://gw.test:8000/{SKILL}/1.0.0"
    assert serve.mlflow == project.mlflow and serve.root == PROJECTS


def test_undeclared_skill_is_not_deployable(project):
    """Skill không khai báo trong `skills`: alias prod, chưa đủ để deploy agent A2A."""
    assert project.packaging("skill-khac") == SkillPackaging()
    serve = project.serve_config("skill-khac")
    assert serve.skill.alias == "prod"
    with pytest.raises(ValueError, match="agent_code, agent_version, api_keys"):
        serve.a2a.require_deployable("skills.skill-khac.a2a")
    project.a2a(SKILL).require_deployable("ok")  # skill ví dụ: đủ


def test_skill_packaging_from_dict():
    """skills.<tên>: alias, a2a (số đọc từ chuỗi, khoá rỗng bỏ, agent_code mặc định)."""
    data = {
        **MINIMAL,
        "skills": {
            "a-b": {
                "alias": "staging",
                "a2a": {
                    "agent_version": "2.1.0-rc.1",
                    "max_active_tasks": "3",
                    "api_keys": [A2A_KEY, ""],
                    "smoke_commands": ["smoke/1.yaml"],
                },
            }
        },
        "log": {"dir": "nhat-ky"},
    }
    cfg = ProjectLoader().from_dict(data)
    pkg = cfg.packaging("a-b")
    assert pkg == SkillPackaging(
        "staging",
        A2AConfig(
            agent_code="a-b",
            agent_version="2.1.0-rc.1",
            max_active_tasks=3,
            api_keys=(A2A_KEY,),
            smoke_commands=("smoke/1.yaml",),
        ),
    )
    assert cfg.group("a-b") == "a-b@2.1.0-rc.1"
    assert cfg.log_path.name == "nhat-ky"


def test_two_projects_share_redis():
    """Hai project dùng chung một Redis: khác tên, khác cổng gateway và dải cổng."""
    loader = ProjectLoader()
    a = loader.load(PROJECTS / "van-thu.yaml", env_file=False)
    b = loader.load(PROJECTS / "thu-nghiem.yaml", env_file=False)
    assert a.redis_url == b.redis_url
    assert a.project != b.project and a.gateway.port != b.gateway.port
    lo_a, hi_a = a.api_port_range
    lo_b, hi_b = b.api_port_range
    assert hi_a < lo_b or hi_b < lo_a


def test_defaults():
    """Chỉ có tên project: mọi giá trị mặc định."""
    cfg = ProjectLoader().from_dict(MINIMAL)
    assert cfg.gateway == GatewayConfig()
    assert cfg.rollout.canary == CanaryConfig()
    assert cfg.config_file is None


def test_values_from_strings():
    """Giá trị nội suy từ ${VAR} là chuỗi: được chuyển kiểu."""
    data = {
        **MINIMAL,
        "gateway": {"port": "9000"},
        "api_port_range": "9101-9109",
        "rollout": {
            "strategy": "CANARY",
            "canary": {"steps": "5, 25", "step_interval_s": "2", "min_requests": "3"},
            "smoke_samples": "1",
        },
    }
    cfg = ProjectLoader().from_dict(data)
    ro = cfg.rollout
    assert cfg.gateway.port == 9000 and cfg.api_port_range == (9101, 9109)
    assert ro.strategy == RolloutStrategy.CANARY and ro.smoke_samples == 1
    assert ro.canary.steps == (5, 25, 100) and ro.canary.min_requests == 3
    assert ro.canary.step_interval_s == 2.0


def test_strategy_override():
    """--strategy ghi đè rollout.strategy; giá trị lạ -> ValueError."""
    cfg = ProjectConfig("p1")
    assert cfg.strategy(None) == RolloutStrategy.BLUEGREEN
    assert cfg.strategy("canary") == RolloutStrategy.CANARY
    with pytest.raises(ValueError, match="--strategy"):
        cfg.strategy("rolling")


@pytest.mark.parametrize(
    "raw, steps",
    [("10,50,100", (10, 50, 100)), (" 5, 25 ", (5, 25, 100)), ([100], (100,))],
)
def test_canary_steps(raw, steps):
    """canary.steps tăng dần, bước cuối luôn là 100."""
    assert ProjectLoader.canary_steps(raw) == steps


@pytest.mark.parametrize("raw", ["", "50,10", "0,50", "10,150", "10,10,100"])
def test_canary_steps_invalid(raw):
    """Bước không tăng dần / ngoài (0, 100] -> ValueError."""
    with pytest.raises(ValueError, match="canary.steps"):
        ProjectLoader.canary_steps(raw)


@pytest.mark.parametrize(
    "raw, ports",
    [("8101-8199", (8101, 8199)), ([9000, 9001], (9000, 9001)), (8101, (8101, 8101))],
)
def test_port_range(raw, ports):
    """api_port_range dạng `đầu-cuối`, list, hoặc một cổng."""
    assert ProjectLoader.port_range(raw) == ports


@pytest.mark.parametrize(
    "data, match",
    [
        ({}, "tên project"),
        ({"project": "Van Thu"}, "tên project"),
        ({**MINIMAL, "skills": ["x"]}, "mapping"),
        ({**MINIMAL, "skills": {"Sai Ten": {}}}, "đường dẫn trên gateway"),
        ({**MINIMAL, "skills": {"a": {"apii": {}}}}, "skills.a"),
        ({**MINIMAL, "skills": {"a": {"a2a": {"cls2": 1}}}}, "skills.a.a2a"),
        ({**MINIMAL, "skills": {"a": {"a2a": {"agent_version": "v1"}}}}, "semver"),
        ({**MINIMAL, "skills": {"a": {"a2a": {"api_keys": ["ngan"]}}}}, "32 ký tự"),
        ({**MINIMAL, "skills": {"a": {"a2a": {"smoke_commands": "x"}}}}, "danh sách"),
        ({**MINIMAL, "log_dir": "logs"}, "mục không hỗ trợ"),
        ({**MINIMAL, "rollout": {"strategy": "rolling"}}, "rollout.strategy"),
        ({**MINIMAL, "api_port_range": "9000-8000"}, "api_port_range"),
        ({**MINIMAL, "rollout": {"canary": {"buoc": [10]}}}, "rollout.canary"),
        ({**MINIMAL, "gateway": {"cong": 1}}, "khóa không hỗ trợ"),
    ],
)
def test_invalid_project(data, match):
    """Lỗi trong file project được báo lúc nạp."""
    with pytest.raises(ValueError, match=match):
        ProjectLoader().from_dict(data)


@pytest.mark.parametrize("name", ["gateway", "Phan Loai", "-x"])
def test_skill_name_must_fit_route(name):
    """Tên skill là tiền tố đường dẫn trên gateway: phải hợp lệ."""
    with pytest.raises(ValueError, match="đường dẫn trên gateway"):
        ProjectConfig.check_skill_name(name)
    assert ProjectConfig.check_skill_name("phan-loai-van-ban") == "phan-loai-van-ban"


def test_missing_project_file(tmp_path):
    """Không có file project -> FileNotFoundError."""
    with pytest.raises(FileNotFoundError):
        ProjectLoader().load(tmp_path / "khong-co.yaml", env_file=False)
