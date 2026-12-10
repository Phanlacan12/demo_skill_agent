"""Lớp bọc MLflow Skill Registry cho một skill (tên lấy từ Settings)."""

import tempfile
from pathlib import Path

import mlflow
from mlflow import MlflowClient
from mlflow.entities.skill_version import SkillVersion
from mlflow.exceptions import MlflowException

from skillops.config import Settings
from skillops.utils import Singleton, get_logger, log_duration

log = get_logger(__name__)


class SkillRegistry(metaclass=Singleton):
    """Singleton: một MlflowClient dùng chung cho mọi thao tác với kho skill."""

    def __init__(self):
        self.settings = Settings()
        self.name = self.settings.skill_name
        self.client = MlflowClient()

    def uri(self, ref: str | int | None = None) -> str:
        return self.settings.skill_uri(ref)

    def register(self, skill_dir: Path, *, status: str = "draft") -> SkillVersion:
        rel = Path(skill_dir).resolve()
        rel = rel.relative_to(self.settings.root) if rel.is_relative_to(self.settings.root) else rel
        with log_duration(log, "registry.register", "Đã đăng ký skill vào kho", skill_dir=str(rel)) as f:
            sv = mlflow.genai.register_skill(source=str(skill_dir), name=self.name, status=status)
            f.update(skill_uri=self.uri(sv.version), status=str(sv.status), digest=(sv.digest or "")[:12])
        return sv

    def get(self, version: int) -> SkillVersion:
        return self.client.get_skill_version(name=self.name, version=int(version))

    def get_by_alias(self, alias: str | None = None) -> SkillVersion | None:
        alias = alias or self.settings.skill_alias
        try:
            return self.client.get_skill_version_by_alias(name=self.name, alias=alias)
        except MlflowException:
            log.debug("registry.alias.missing", "Alias chưa trỏ tới version nào", skill_uri=self.uri(alias))
            return None

    def pull(self, version: int) -> Path:
        """Tải một version về thư mục tạm; MLflow kiểm digest khi tải."""
        dest = Path(tempfile.mkdtemp(prefix="skillpull_")) / self.name
        with log_duration(
            log, "registry.pull", "Đã tải skill từ kho", level="debug", skill_uri=self.uri(int(version)), dest=str(dest)
        ):
            return Path(mlflow.genai.pull(self.uri(int(version)), destination=dest))

    def set_tags(self, version: int, tags: dict) -> None:
        for k, v in tags.items():
            self.client.set_skill_version_tag(name=self.name, version=int(version), key=k, value=str(v))
        log.debug("registry.tags.set", "Đã gắn tag", skill_uri=self.uri(int(version)), tags=tags)

    def set_status(self, version: int, status: str) -> None:
        self.client.update_skill_version(name=self.name, version=int(version), status=status)
        log.info("registry.status.set", "Đã đổi trạng thái version", skill_uri=self.uri(int(version)), status=status)

    def set_alias(self, version: int, alias: str | None = None) -> None:
        alias = alias or self.settings.skill_alias
        self.client.set_skill_alias(name=self.name, alias=alias, version=int(version))
        log.info("registry.alias.set", "Đã chuyển alias", alias=alias, skill_uri=self.uri(int(version)))
