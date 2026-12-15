"""Đọc lệnh `ar.run.v1` (data part của SendMessage, `$defs/RunCommand`)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from skillops.a2a import RUN_SCHEMA


def run_part(message: dict[str, Any]) -> dict[str, Any] | None:
    """Data part `ar.run.v1` trong message A2A; None nếu không có."""
    for part in message.get("parts") or []:
        data = part.get("data") if isinstance(part, dict) else None
        if isinstance(data, dict) and data.get("schema") == RUN_SCHEMA:
            return data
    return None


@dataclass(frozen=True)
class RunCommand:
    """Lớp bọc chỉ đọc quanh một lệnh ar.run.v1."""

    raw: dict[str, Any]

    @property
    def agent_code(self) -> str:
        """`agentCode` của lệnh."""
        return str(self.raw.get("agentCode") or "")

    @property
    def agent_version(self) -> str:
        """`agentVersion` của lệnh."""
        return str(self.raw.get("agentVersion") or "")

    @property
    def operation(self) -> str:
        """Thao tác (mặc định `score`)."""
        return str(self.raw.get("operation") or "score")

    def files(self, key: str) -> list[dict[str, Any]]:
        """Mọi tệp của ô input `key`: `{fileId, name, format, ref: {url, sha256,
        sizeBytes}}`."""
        for item in self.raw.get("inputs") or []:
            if item.get("key") == key:
                return list(item.get("files") or [])
        return []

    def file(self, key: str) -> dict[str, Any] | None:
        """Tệp đầu tiên của ô `key` (ô `maxFiles: 1`); None nếu không có."""
        files = self.files(key)
        return files[0] if files else None

    @property
    def input_keys(self) -> list[str]:
        """Các ô input có trong lệnh."""
        return [str(i.get("key")) for i in self.raw.get("inputs") or []]

    def slot_url(self, name: str) -> str | None:
        """URL ký sẵn để PUT khe đầu ra `name`; None nếu lệnh không cấp."""
        for slot in (self.raw.get("output") or {}).get("slots") or []:
            if slot.get("name") == name:
                return str(slot["url"])
        return None

    @property
    def error_url(self) -> str | None:
        """URL ký sẵn để PUT error.json."""
        url = (self.raw.get("errorOutput") or {}).get("url")
        return str(url) if url else None

    @property
    def repositories(self) -> list[dict[str, Any]]:
        """Kho mã của lệnh (`archiveV2` hoặc `cloneUrl` + `credential`)."""
        return list(self.raw.get("repositories") or [])

    @property
    def knowledge(self) -> list[dict[str, Any]]:
        """Gói tri thức nền tảng giao (`KnowledgeItem`)."""
        return list(self.raw.get("knowledge") or [])

    @property
    def options(self) -> dict[str, Any]:
        """Tuỳ chọn người chạy chọn (theo `declaration.options` của card)."""
        return dict(self.raw.get("options") or {})

    @property
    def correlation(self) -> dict[str, Any]:
        """`correlation`: jobId, commandId, mode..."""
        return dict(self.raw.get("correlation") or {})

    @property
    def command_id(self) -> str:
        """`correlation.commandId`."""
        return str(self.correlation.get("commandId") or "")

    @property
    def direct_llm(self) -> dict[str, Any]:
        """`directLlm` (cách 2); rỗng nếu lệnh không mang."""
        return dict(self.raw.get("directLlm") or {})

    @property
    def execution(self) -> dict[str, Any]:
        """`execution` (cách 1, LLM gateway); skillops chỉ dùng direct."""
        return dict(self.raw.get("execution") or {})

    @property
    def bind(self) -> dict[str, str]:
        """Định danh lượt mà phong bì khoá của directLlm phải khớp."""
        return {
            "commandId": self.command_id,
            "agentCode": self.agent_code,
            "agentVersion": self.agent_version,
        }

    @property
    def deadline(self) -> datetime | None:
        """`limits.deadline` (UTC); None nếu lệnh không ghi."""
        raw = (self.raw.get("limits") or {}).get("deadline")
        if not raw:
            return None
        value = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        return value if value.tzinfo else value.replace(tzinfo=UTC)
