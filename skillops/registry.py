"""Lớp bọc MLflow Skill Registry cho một skill."""

from __future__ import annotations

import tempfile
from pathlib import Path

import mlflow
from mlflow import MlflowClient
from mlflow.entities.skill_version import SkillVersion
from mlflow.exceptions import MlflowException

from skillops.config import ServeConfig, SkillOpsConfig
from skillops.utils import ConfigSingleton, LogManager

log = LogManager().get_logger(__name__)


class SkillRegistry(metaclass=ConfigSingleton):
    """Singleton: một MlflowClient dùng chung cho mọi thao tác với kho của skill."""

    def __init__(self, cfg: SkillOpsConfig | ServeConfig):
        """Đặt tracking URI, biến môi trường MLflow theo cfg.mlflow rồi tạo client.

        Chỉ dùng cfg.mlflow và cfg.skill: nhận cả config dev lẫn config serve.
        """
        cfg.mlflow.apply()
        self.cfg = cfg
        self.name = cfg.skill.name
        self.client = MlflowClient(tracking_uri=cfg.mlflow.tracking_uri)

    @property
    def tracking_uri(self) -> str:
        """Địa chỉ MLflow server đang dùng."""
        return self.cfg.mlflow.tracking_uri

    def uri(self, ref: str | int | None = None) -> str:
        """skills:/<name>/<version> hoặc skills:/<name>@<alias>."""
        return self.cfg.skill.uri(ref)

    def register(self, skill_dir: Path, *, status: str = "draft") -> SkillVersion:
        """Đóng gói thư mục skill thành version mới."""
        with log.duration(
            "registry.register", "Đã đăng ký skill vào kho", skill_dir=str(skill_dir)
        ) as f:
            sv = mlflow.genai.register_skill(
                source=str(skill_dir), name=self.name, status=status
            )
            f.update(
                skill_uri=self.uri(sv.version),
                status=str(sv.status),
                digest=(sv.digest or "")[:12],
            )
        return sv

    def get(self, version: int) -> SkillVersion:
        """Một version theo số."""
        return self.client.get_skill_version(name=self.name, version=int(version))

    def get_by_alias(self, alias: str | None = None) -> SkillVersion | None:
        """Version đang mang alias (mặc định alias trong config), None nếu chưa có."""
        alias = alias or self.cfg.skill.alias
        try:
            return self.client.get_skill_version_by_alias(name=self.name, alias=alias)
        except MlflowException:
            log.debug(
                "registry.alias.missing",
                "Alias chưa trỏ tới version nào",
                skill_uri=self.uri(alias),
            )
            return None

    def pull(self, version: int) -> Path:
        """Tải một version về thư mục tạm; MLflow kiểm digest khi tải."""
        dest = Path(tempfile.mkdtemp(prefix="skillpull_")) / self.name
        uri = self.uri(int(version))
        with log.duration(
            "registry.pull",
            "Đã tải skill từ kho",
            level="debug",
            skill_uri=uri,
            dest=str(dest),
        ):
            return Path(mlflow.genai.pull(uri, destination=dest))

    def set_tags(self, version: int, tags: dict) -> None:
        """Gắn nhiều tag lên một version."""
        for k, v in tags.items():
            self.client.set_skill_version_tag(
                name=self.name, version=int(version), key=k, value=str(v)
            )
        log.debug(
            "registry.tags.set",
            "Đã gắn tag",
            skill_uri=self.uri(int(version)),
            tags=tags,
        )

    def set_status(self, version: int, status: str) -> None:
        """Đổi trạng thái version (draft / active / deprecated)."""
        self.client.update_skill_version(
            name=self.name, version=int(version), status=status
        )
        log.info(
            "registry.status.set",
            "Đã đổi trạng thái version",
            skill_uri=self.uri(int(version)),
            status=status,
        )

    def set_alias(self, version: int, alias: str | None = None) -> None:
        """Chuyển alias (mặc định alias trong config) sang version."""
        alias = alias or self.cfg.skill.alias
        self.client.set_skill_alias(name=self.name, alias=alias, version=int(version))
        log.info(
            "registry.alias.set",
            "Đã chuyển alias",
            alias=alias,
            skill_uri=self.uri(int(version)),
        )
