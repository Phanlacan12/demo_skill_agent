"""Tra các skill của một project trên MLflow Skill Registry (người deploy).

Chỉ cần file project: tracking server lấy từ mục `mlflow` của project, alias từ
`skills.<tên>.alias`. Không đọc gì của người viết skill.
"""

from __future__ import annotations

from typing import Any

from mlflow.exceptions import MlflowException

from skillops.deploy.project import ProjectConfig
from skillops.utils import ConfigSingleton, LogManager

log = LogManager().get_logger(__name__)


class ProjectRegistry(metaclass=ConfigSingleton):
    """Singleton: một MlflowClient tới tracking server của project.

    client: chỉ truyền khi test.
    """

    def __init__(self, cfg: ProjectConfig, client: Any = None) -> None:
        """Chưa tạo client (tạo khi cần)."""
        self.cfg = cfg
        self._client = client

    @property
    def client(self) -> Any:
        """MlflowClient tới cfg.mlflow.tracking_uri (tạo lần đầu)."""
        if self._client is None:
            from mlflow import MlflowClient

            self.cfg.mlflow.apply()
            self._client = MlflowClient(tracking_uri=self.cfg.mlflow.tracking_uri)
        return self._client

    def resolve(self, name: str, version: int | None = None) -> Any:
        """SkillVersion cần phục vụ: `version` nếu có, không thì version mang alias.

        None nếu alias chưa trỏ tới version nào.
        """
        if version is not None:
            return self.client.get_skill_version(name=name, version=int(version))
        alias = self.cfg.packaging(name).alias
        try:
            return self.client.get_skill_version_by_alias(name=name, alias=alias)
        except MlflowException:
            return None
