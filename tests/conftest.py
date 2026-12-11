"""Cấu hình chung cho test: không cần MLflow server, không cần API key.

Biến môi trường phải được đặt TRƯỚC khi import skillops, vì skillops.config nạp .env ngay khi import
(load_dotenv không ghi đè biến đã có nên các giá trị dưới đây thắng .env).
"""

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))  # để import được api.py, pipeline.py ở thư mục gốc

os.environ.update(
    {
        "SKILL_MODEL": "offline",
        "MLFLOW_TRACKING_URI": "http://127.0.0.1:9",  # cổng không có gì: test nào lỡ gọi MLflow thật sẽ lỗi ngay
        "MLFLOW_SKILL_NAME": "phan-loai-van-ban",
        "MLFLOW_SKILL_ALIAS": "prod",
        "MLFLOW_DISABLE_AGENT_HINT": "1",
        "LOG_LEVEL": "DEBUG",
        "LOG_FORMAT": "text",
    }
)

import pytest  # noqa: E402  # pylint: disable=wrong-import-position

SKILLS = {v: ROOT / "skills" / v / "phan-loai-van-ban" for v in ("v1", "v2", "v3")}


@pytest.fixture
def skill_dir():
    """Thư mục skill v3 (bản đạt gate)."""
    return SKILLS["v3"]


@pytest.fixture
def eval_rows():
    import json

    lines = (ROOT / "data" / "eval.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


@pytest.fixture
def store():
    """StateStore trên Redis giả trong bộ nhớ (fakeredis); gateway/deployer gọi StateStore() đều nhận bản này."""
    import fakeredis

    from skillops.state import StateStore

    StateStore.reset()
    s = StateStore(client=fakeredis.FakeRedis(decode_responses=True))
    yield s
    StateStore.reset()
