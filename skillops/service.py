"""Phục vụ bản skill đang mang alias (mặc định @prod): nền của API.

Tiến trình do `skillops deploy` dựng được ghim một version (DeployRuntime): không
đi theo alias, không reload tại chỗ; đổi bản bằng cách dựng tiến trình mới.

Agent: ServeConfig.agent nếu có (dev thử), không thì agent đã eval của version
(tag `agent`), để prod chạy đúng điều kiện đã qua gate. LLM khi chạy thật theo
directLlm của từng lệnh A2A (skillops.a2a.llm).
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from skillops.agent import AgentFactory, BaseAgent
from skillops.config import AGENT_TAG, AgentConfig, ServeConfig
from skillops.deploy.runtime import DeployRuntime
from skillops.utils import ConfigSingleton, LogManager

log = LogManager().get_logger(__name__)


@dataclass(frozen=True)
class LoadedSkill:
    """Bản skill đã nạp: số version, metadata, thư mục đã pull, agent dựng từ đó."""

    version: int
    skill_version: str | None
    digest: str
    agent: BaseAgent
    model: str
    skill_dir: Path


class SkillService(metaclass=ConfigSingleton):
    """Singleton: giữ đúng một agent của bản đang mang alias cho cả tiến trình API.

    `reload()` dựng agent mới ở ngoài rồi mới tráo vào, nên các request đang chạy
    vẫn dùng bản cũ cho tới khi xong và không request nào thấy trạng thái dở dang.
    """

    def __init__(
        self,
        cfg: ServeConfig,
        registry: Any = None,
        runtime: DeployRuntime | None = None,
    ):
        """registry bỏ trống: SkillRegistry(cfg); truyền bản giả khi test.

        runtime bỏ trống: đọc từ biến môi trường (DeployRuntime.from_env).
        """
        self.cfg = cfg
        self.runtime = runtime if runtime is not None else DeployRuntime.from_env()
        if registry is None:
            from skillops.registry import SkillRegistry

            registry = SkillRegistry(cfg)
        self.registry = registry
        self._current: LoadedSkill | None = None
        self._reload_lock = threading.Lock()

    @property
    def pinned_version(self) -> int | None:
        """Version được ghim (tiến trình do deploy dựng), None nếu đi theo alias."""
        return self.runtime.pin_version

    def reload(self) -> LoadedSkill:
        """Phân giải alias (hoặc version ghim), pull đúng version đó, tráo agent vào."""
        pinned = self.pinned_version
        skill = self.registry.uri(pinned)
        with (
            self._reload_lock,
            log.duration("service.reload", "Đã nạp bản skill", skill=skill) as f,
        ):
            sv = (
                self.registry.get(pinned)
                if pinned is not None
                else self.registry.get_by_alias()
            )
            if sv is None:
                raise RuntimeError(
                    f"Chưa có version nào mang {skill}; chạy promote trước"
                )
            previous = self._current.version if self._current else None
            agent_cfg = self.agent_config(sv)
            skill_dir = Path(self.registry.pull(sv.version))
            agent = AgentFactory().build(skill_dir, agent_cfg, self.cfg.root)
            loaded = LoadedSkill(
                int(sv.version),
                sv.tags.get("skill_version"),
                sv.digest,
                agent,
                agent_cfg.model,
                skill_dir,
            )
            self._current = loaded
            f.update(
                version=sv.version,
                previous_version=previous,
                digest=(sv.digest or "")[:12],
                model=agent_cfg.model,
            )
            return loaded

    def agent_config(self, sv: Any) -> AgentConfig:
        """Agent để phục vụ version `sv`.

        cfg.agent nếu có, không thì tag `agent` (agent đã eval). Version chưa
        eval chính thức -> RuntimeError.
        """
        agent = self.cfg.agent
        if agent is None:
            raw = sv.tags.get(AGENT_TAG)
            if not raw:
                raise RuntimeError(
                    f"{self.registry.uri(int(sv.version))} chưa eval chính thức "
                    f"(thiếu tag {AGENT_TAG}): chạy skillops eval --version "
                    f"{sv.version}"
                )
            agent = AgentConfig.from_tag(raw)
        return agent

    @property
    def current(self) -> LoadedSkill:
        """Bản đang phục vụ (nạp lần đầu khi cần)."""
        return self._current or self.reload()

    def info(self) -> dict:
        """Thông tin bản đang phục vụ (cho /health; deploy kiểm version + digest)."""
        loaded = self.current
        return {
            "skill": self.registry.uri(self.pinned_version),
            "tracking_uri": self.cfg.mlflow.tracking_uri,
            "version": loaded.version,
            "skill_version": loaded.skill_version,
            "digest": loaded.digest,
            "model": loaded.model,
            "pinned": self.runtime.pinned,
            "deployment_id": self.runtime.deployment_id,
        }
