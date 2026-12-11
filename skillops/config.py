"""Cấu hình đọc từ .env (biến môi trường đã set sẵn trong shell được ưu tiên hơn)."""

import os
from pathlib import Path

from dotenv import load_dotenv

from skillops.utils import Singleton

ROOT = Path(__file__).resolve().parent.parent

# ===== Tên model của agent (đặt bằng biến môi trường SKILL_MODEL trong .env) =====
# Giá trị đặc biệt: dùng model giả lập skillops/offline_model.py, không cần API key.
# Giá trị khác là tên model LangChain dạng "<provider>:<model>", vd "anthropic:claude-sonnet-4-5".
OFFLINE_MODEL = "offline"
# Dùng khi .env không đặt SKILL_MODEL
DEFAULT_SKILL_MODEL = OFFLINE_MODEL

# ===== Chiến lược chuyển traffic khi triển khai bản mới (ROLLOUT_STRATEGY) =====
BLUEGREEN = "bluegreen"  # bản mới khỏe -> chuyển 100% traffic một lần
CANARY = "canary"  # chuyển dần theo CANARY_STEPS (%), theo dõi tỉ lệ lỗi sau mỗi bước
ROLLOUT_STRATEGIES = (BLUEGREEN, CANARY)


def parse_canary_steps(raw: str) -> list[int]:
    """Chuỗi `10,50,100` -> [10, 50, 100]: tăng dần, trong (0, 100], bước cuối luôn là 100."""
    steps = [int(s) for s in raw.replace(" ", "").split(",") if s]
    if not steps or any(not 0 < s <= 100 for s in steps) or steps != sorted(set(steps)):
        raise ValueError(f"CANARY_STEPS={raw!r} phải là các số tăng dần trong (0, 100], vd 10,50,100")
    return steps if steps[-1] == 100 else [*steps, 100]


class Settings(metaclass=Singleton):  # pylint: disable=too-many-instance-attributes  # túi cấu hình
    """Singleton: nạp .env đúng một lần, mọi nơi dùng chung `Settings()`."""

    def __init__(self, env_file: Path = ROOT / ".env"):
        load_dotenv(env_file)
        # stdout của CLI chỉ dành cho kết quả lệnh: tắt dòng "View run ..." mà mlflow in ra stdout
        os.environ.setdefault("MLFLOW_SUPPRESS_PRINTING_URL_TO_STDOUT", "true")
        os.environ.setdefault("MLFLOW_DISABLE_AGENT_HINT", "1")
        self.root = ROOT
        # mlflow tự đọc các biến MLFLOW_* / AWS_* từ môi trường, nên tracking URI phải được đặt vào os.environ
        self.tracking_uri = os.environ.setdefault("MLFLOW_TRACKING_URI", "http://localhost:5001")
        self.experiment = os.getenv("MLFLOW_EXPERIMENT_NAME", "skill-phan-loai-van-ban")
        self.skill_name = os.getenv("MLFLOW_SKILL_NAME", "phan-loai-van-ban")
        self.skill_alias = os.getenv("MLFLOW_SKILL_ALIAS", "prod")
        self.skill_model = os.getenv("SKILL_MODEL", DEFAULT_SKILL_MODEL)
        self.log_level = os.getenv("LOG_LEVEL", "INFO")
        self.log_format = os.getenv("LOG_FORMAT", "text")

        # ===== Trạng thái service (Redis) và triển khai qua gateway =====
        self.redis_url = os.getenv("REDIS_URL", "redis://localhost:6379/0")
        # Tiến trình API do `pipeline.py deploy` dựng được ghim đúng một version (không đi theo alias)
        pinned = os.getenv("SKILL_VERSION", "").strip()
        self.pinned_version = int(pinned) if pinned else None
        self.deployment_id = os.getenv("DEPLOYMENT_ID") or None
        self.gateway_port = int(os.getenv("GATEWAY_PORT", "8000"))
        lo, _, hi = os.getenv("API_PORT_RANGE", "8101-8199").partition("-")
        self.api_port_range = (int(lo), int(hi or lo))
        self.rollout_strategy = os.getenv("ROLLOUT_STRATEGY", "bluegreen").strip().lower()
        if self.rollout_strategy not in ROLLOUT_STRATEGIES:
            raise ValueError(f"ROLLOUT_STRATEGY={self.rollout_strategy!r}, chỉ nhận: {', '.join(ROLLOUT_STRATEGIES)}")
        self.canary_steps = parse_canary_steps(os.getenv("CANARY_STEPS", "10,50,100"))
        self.canary_step_interval_s = float(os.getenv("CANARY_STEP_INTERVAL_S", "30"))
        self.canary_max_error_rate = float(os.getenv("CANARY_MAX_ERROR_RATE", "0.05"))
        self.canary_min_requests = int(os.getenv("CANARY_MIN_REQUESTS", "5"))
        self.deploy_health_timeout_s = float(os.getenv("DEPLOY_HEALTH_TIMEOUT_S", "120"))
        self.drain_timeout_s = float(os.getenv("DRAIN_TIMEOUT_S", "30"))
        self.smoke_samples = int(os.getenv("SMOKE_SAMPLES", "3"))

    def skill_uri(self, ref: str | int | None = None) -> str:
        """skills:/<name>/<version> nếu ref là số, ngược lại skills:/<name>@<alias> (mặc định alias serve)."""
        ref = str(self.skill_alias if ref is None else ref)
        return f"skills:/{self.skill_name}/{ref}" if ref.isdigit() else f"skills:/{self.skill_name}@{ref}"

    def as_log_fields(self) -> dict:
        """Các trường an toàn để ghi log (không có mật khẩu)."""
        return {
            "tracking_uri": self.tracking_uri,
            "experiment": self.experiment,
            "skill": self.skill_uri(),
            "model": self.skill_model,
            "pinned_version": self.pinned_version,
            "deployment_id": self.deployment_id,
        }

    def __repr__(self) -> str:
        return (
            f"Settings(tracking_uri={self.tracking_uri!r}, experiment={self.experiment!r}, "
            f"skill={self.skill_uri()!r}, model={self.skill_model!r})"
        )


settings = Settings()  # import skillops.config là đã nạp .env
