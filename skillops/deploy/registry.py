"""Tra version cần phục vụ của các skill trong một project trên MLflow Skill Registry.

Một project chứa nhiều skill, mỗi skill dùng MLflow trong skillops.yaml của nó (mục
`mlflow`), nên không dùng SkillRegistry (singleton theo đúng một config skill).
"""

from __future__ import annotations

from typing import Any

from mlflow.exceptions import MlflowException

from skillops.config import SkillOpsConfig
from skillops.deploy.project import ProjectConfig
from skillops.utils import ConfigSingleton


class ProjectRegistry(metaclass=ConfigSingleton):
    """Singleton: một MlflowClient cho mỗi tracking server mà các skill dùng.

    client: chỉ truyền khi test (dùng cho mọi skill).
    """

    def __init__(self, cfg: ProjectConfig, client: Any = None) -> None:
        """Chưa tạo client nào (tạo khi cần, theo tracking_uri của skill)."""
        self.cfg = cfg
        self._clients: dict[str, Any] = {}
        self._fixed = client

    def client(self, skill: SkillOpsConfig) -> Any:
        """MlflowClient tới tracking server của skill."""
        if self._fixed is not None:
            return self._fixed
        uri = skill.mlflow.tracking_uri
        if uri not in self._clients:
            from mlflow import MlflowClient

            skill.mlflow.apply()
            self._clients[uri] = MlflowClient(tracking_uri=uri)
        return self._clients[uri]

    def resolve(self, skill: SkillOpsConfig, version: int | None = None) -> Any:
        """SkillVersion cần phục vụ: `version` nếu có, không thì version mang alias.

        None nếu alias chưa trỏ tới version nào.
        """
        client, name = self.client(skill), skill.skill.name
        if version is not None:
            return client.get_skill_version(name=name, version=int(version))
        try:
            return client.get_skill_version_by_alias(name=name, alias=skill.skill.alias)
        except MlflowException:
            return None
