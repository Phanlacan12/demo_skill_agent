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

# ===== Agent A2A trên nền tảng Agent Review (agent/, skillops/a2a/) =====
# agentCode của card (cố định qua các phiên bản) và mã agent nghiệp vụ trên nền tảng (integration.code)
AGENT_CODE = "agent-phan-loai-van-ban"
INTEGRATION_CODE = "PLVB"


def agent_version_for(registry_version: int, patch: int = 0) -> str:
    """agentVersion (= tag image) của bản skill `skills:/<name>/<N>` trong Skill Registry: 1.<N>.<patch>.

    Đổi code agent hoặc khoá RSA mà không đổi skill thì tăng patch (card đổi → agentVersion phải đổi).
    """
    return f"1.{int(registry_version)}.{int(patch)}"


class Settings(metaclass=Singleton):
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
        }

    def __repr__(self) -> str:
        return (
            f"Settings(tracking_uri={self.tracking_uri!r}, experiment={self.experiment!r}, "
            f"skill={self.skill_uri()!r}, model={self.skill_model!r})"
        )


settings = Settings()  # import skillops.config là đã nạp .env
