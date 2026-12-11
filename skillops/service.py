"""Phục vụ bản skill đang mang alias @prod, hoặc đúng một version nếu tiến trình được ghim (SKILL_VERSION)."""

import threading
from dataclasses import dataclass

from skillops.agent import SkillAgent
from skillops.registry import SkillRegistry
from skillops.utils import Singleton, get_logger, log_duration, preview

log = get_logger(__name__)


@dataclass(frozen=True)
class LoadedSkill:
    version: int
    skill_version: str | None
    digest: str
    agent: SkillAgent


class SkillService(metaclass=Singleton):
    """Singleton: giữ đúng một agent của bản @prod cho cả tiến trình API.

    `reload()` dựng agent mới ở ngoài rồi mới tráo vào, nên các request đang chạy vẫn dùng bản cũ
    cho tới khi xong và không request nào thấy trạng thái dở dang.
    """

    def __init__(self):
        self.registry = SkillRegistry()
        self._current: LoadedSkill | None = None
        self._reload_lock = threading.Lock()

    @property
    def pinned_version(self) -> int | None:
        """Tiến trình do `pipeline.py deploy` dựng được ghim một version: không đi theo alias, không reload."""
        return self.registry.settings.pinned_version

    def reload(self) -> LoadedSkill:
        pinned = self.pinned_version
        uri = self.registry.uri(pinned)
        with self._reload_lock, log_duration(log, "service.reload", "Đã nạp skill", skill=uri) as f:
            # phân giải alias -> version trước rồi pull đúng version đó, để thông tin trả về khớp nội dung đã nạp
            sv = self.registry.get(pinned) if pinned is not None else self.registry.get_by_alias()
            if sv is None:
                raise RuntimeError(f"Chưa có version nào mang {uri}; chạy promote trước")
            previous = self._current.version if self._current else None
            agent = SkillAgent(self.registry.pull(sv.version))
            self._current = LoadedSkill(sv.version, sv.tags.get("skill_version"), sv.digest, agent)
            f.update(version=sv.version, previous_version=previous, digest=sv.digest[:12])
            return self._current

    @property
    def current(self) -> LoadedSkill:
        return self._current or self.reload()

    def classify(self, text: str) -> dict:
        loaded = self.current  # chụp một lần cho cả request
        result = {**loaded.agent.invoke(text), "skill_version": loaded.version}
        # văn bản của người dùng có thể nhạy cảm: INFO chỉ ghi độ dài, nội dung rút gọn chỉ có ở DEBUG
        log.info(
            "service.classify",
            "Đã phân loại văn bản",
            skill_version=loaded.version,
            text_len=len(text),
            don_vi=result.get("don_vi"),
            valid_json=result.get("valid_json"),
        )
        log.debug("service.classify.input", "Văn bản đầu vào", text=preview(text))
        return result

    def info(self) -> dict:
        loaded = self.current
        return {
            "skill": self.registry.uri(self.pinned_version),
            "tracking_uri": self.registry.settings.tracking_uri,
            "version": loaded.version,
            "skill_version": loaded.skill_version,
            "digest": loaded.digest,
            "pinned": self.pinned_version is not None,
            "deployment_id": self.registry.settings.deployment_id,
        }
