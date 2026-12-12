"""Phục vụ bản skill đang mang alias (mặc định @prod): nền của API."""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Any

from skillops.agent import SkillAgent
from skillops.config import SkillOpsConfig
from skillops.utils import ConfigSingleton, LogManager, StructLogger

log = LogManager().get_logger(__name__)


@dataclass(frozen=True)
class LoadedSkill:
    """Bản skill đã nạp: số version, metadata, agent dựng từ nội dung đã pull."""

    version: int
    skill_version: str | None
    digest: str
    agent: SkillAgent


class SkillService(metaclass=ConfigSingleton):
    """Singleton: giữ đúng một agent của bản đang mang alias cho cả tiến trình API.

    `reload()` dựng agent mới ở ngoài rồi mới tráo vào, nên các request đang chạy
    vẫn dùng bản cũ cho tới khi xong và không request nào thấy trạng thái dở dang.
    """

    def __init__(self, cfg: SkillOpsConfig, registry: Any = None):
        """registry bỏ trống: SkillRegistry(cfg); truyền bản giả khi test."""
        self.cfg = cfg
        if registry is None:
            from skillops.registry import SkillRegistry

            registry = SkillRegistry(cfg)
        self.registry = registry
        self._current: LoadedSkill | None = None
        self._reload_lock = threading.Lock()

    def reload(self) -> LoadedSkill:
        """Phân giải alias -> version, pull đúng version đó, dựng agent rồi tráo vào."""
        skill = self.registry.uri()
        with (
            self._reload_lock,
            log.duration("service.reload", "Đã nạp bản skill", skill=skill) as f,
        ):
            sv = self.registry.get_by_alias()
            if sv is None:
                raise RuntimeError(
                    f"Chưa có version nào mang {skill}; chạy promote trước"
                )
            previous = self._current.version if self._current else None
            agent = SkillAgent(self.registry.pull(sv.version), self.cfg.agent)
            loaded = LoadedSkill(
                int(sv.version), sv.tags.get("skill_version"), sv.digest, agent
            )
            self._current = loaded
            f.update(
                version=sv.version,
                previous_version=previous,
                digest=(sv.digest or "")[:12],
            )
            return loaded

    @property
    def current(self) -> LoadedSkill:
        """Bản đang phục vụ (nạp lần đầu khi cần)."""
        return self._current or self.reload()

    def invoke(self, text: str) -> dict[str, Any]:
        """Gọi skill.

        Trả về {"output": JSON | None, "raw": câu trả lời, "valid_json",
        "skill_version"}.
        """
        loaded = self.current  # chụp một lần cho cả request
        res = loaded.agent.invoke(text)
        # văn bản người dùng có thể nhạy cảm: INFO chỉ ghi độ dài, nội dung chỉ ở DEBUG
        log.info(
            "service.invoke",
            "Đã gọi skill",
            skill_version=loaded.version,
            text_len=len(text),
            valid_json=res.valid_json,
            output_keys=sorted(res.output) if res.output else None,
            duration_ms=res.latency_ms,
        )
        log.debug(
            "service.invoke.input", "Văn bản đầu vào", text=StructLogger.preview(text)
        )
        return {
            "output": res.output,
            "raw": res.text,
            "valid_json": res.valid_json,
            "skill_version": loaded.version,
        }

    def info(self) -> dict:
        """Thông tin bản đang phục vụ (cho /health)."""
        loaded = self.current
        return {
            "skill": self.registry.uri(),
            "tracking_uri": self.cfg.mlflow.tracking_uri,
            "version": loaded.version,
            "skill_version": loaded.skill_version,
            "digest": loaded.digest,
        }
