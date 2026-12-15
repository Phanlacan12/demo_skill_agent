"""Cấu hình chung cho test: không cần MLflow server, không cần API key.

Ví dụ chia theo vai trò: phat-trien-skill/skillops.yaml (người phát triển skill) và
trien-khai/van-thu.yaml (người deploy). Config nội suy
${MLFLOW_TRACKING_URI}, ${SKILL_MODEL}... từ biến môi trường đặt ở đây. Test nạp
config với env_file=False để .env của máy không chen vào. skillops chỉ đọc các biến
này lúc nạp config / cấu hình log, không đọc lúc import, nên đặt sau import được.
"""

import json
import os
from pathlib import Path

import pytest

from skillops.config import ConfigLoader
from skillops.evaluation import ScorerFactory
from skillops.utils import ConfigSingleton

ROOT = Path(__file__).resolve().parent.parent
EXAMPLE = ROOT / "examples" / "phan-loai-van-ban"
DEV = EXAMPLE / "phat-trien-skill"  # người phát triển skill
CONFIG = DEV / "skillops.yaml"
PROJECTS = EXAMPLE / "trien-khai"  # người deploy
PROJECT = PROJECTS / "van-thu.yaml"
SKILL = "phan-loai-van-ban"
SKILLS = {v: DEV / "skills" / v / "phan-loai-van-ban" for v in ("v1", "v2", "v3", "v4")}
# agent A2A của skill trong project van-thu: nhóm định tuyến <skill>@<agent_version>
AGENT_VERSION = "1.0.0"
GROUP = f"{SKILL}@{AGENT_VERSION}"
A2A_KEY = "k" * 43

os.environ.update(
    {
        "SKILL_MODEL": "offline",
        # cổng không có gì: test nào lỡ gọi MLflow thật sẽ lỗi ngay
        "MLFLOW_TRACKING_URI": "http://127.0.0.1:9",
        # Redis thật không bao giờ được gọi: test dùng fakeredis (fixture store)
        "REDIS_URL": "redis://127.0.0.1:9/0",
        "ROLLOUT_STRATEGY": "bluegreen",
        "CANARY_STEP_INTERVAL_S": "30",
        "MLFLOW_DISABLE_AGENT_HINT": "1",
        "LOG_LEVEL": "DEBUG",
        "LOG_FORMAT": "text",
        # khối skills.<tên>.a2a của project ví dụ
        "A2A_KEY": A2A_KEY,
        "AGENT_LLM_PRIVATE_KEY_FILE": "khoa/agent-llm.pem",
        "GATEWAY_PUBLIC_URL": "http://gw.test:8000",
    }
)


@pytest.fixture(autouse=True)
def fresh_singletons():
    """Mỗi test bắt đầu với singleton theo config mới, bảng scorer gốc, Redis mới."""
    from skillops.deploy.state import RedisClients

    yield
    ConfigSingleton.reset_all()
    ScorerFactory.reset()
    RedisClients.reset()


@pytest.fixture
def cfg():
    """Config của ví dụ phân loại văn bản."""
    return ConfigLoader().load(CONFIG, env_file=False)


@pytest.fixture
def serve_cfg(project):
    """ServeConfig của skill ví dụ trong project van-thu (agent A2A)."""
    return project.serve_config(SKILL)


@pytest.fixture
def skill_dir():
    """Thư mục skill v3 (bản đạt gate)."""
    return SKILLS["v3"]


@pytest.fixture
def eval_rows():
    """Các dòng của goldset ví dụ."""
    lines = (DEV / "data" / "eval.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


@pytest.fixture
def project():
    """Config của project ví dụ van-thu (luồng ship)."""
    from skillops.deploy.project import ProjectLoader

    return ProjectLoader().load(PROJECT, env_file=False)


@pytest.fixture
def project_store(project):
    """StateStore của project trên Redis giả trong bộ nhớ (fakeredis).

    StateStore(project) ở mọi nơi nhận đúng bản này; heartbeat của API (đi qua
    RedisClients theo redis_url) cũng ghi vào cùng Redis giả.
    """
    import fakeredis

    from skillops.deploy.state import RedisClients, StateStore

    client = fakeredis.FakeRedis(decode_responses=True)
    RedisClients().put(project.redis_url, client)
    return StateStore(project, client=client)


@pytest.fixture
def store(project_store):
    """Trạng thái của agent ví dụ trong project van-thu (nhóm GROUP, SkillState)."""
    return project_store.skill(GROUP)
