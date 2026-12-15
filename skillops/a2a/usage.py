"""Usage LLM của một lượt chạy (hợp đồng A2A 1.3.0).

Cộng đúng trường `usage` mà API LLM trả về ở mỗi lần gọi (không ước lượng), tách
theo (model, via, providerType) để nền tảng tính usage / chi phí. `input_tokens`
KHÔNG gồm token cache (quy ước Anthropic).
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any

MAX_REQUEST_IDS = 500
# bộ đếm của một dòng byModel[], theo đúng tên trường của hợp đồng
COUNTERS = (
    "calls",
    "failedCalls",
    "inputTokens",
    "outputTokens",
    "cacheReadTokens",
    "cacheCreationTokens",
    "durationMs",
)


@dataclass
class ModelUsage:
    """Usage của một (model, via, providerType): bộ đếm + id của API."""

    model: str
    via: str = "direct"
    provider: str = ""
    counts: dict[str, int] = field(default_factory=lambda: dict.fromkeys(COUNTERS, 0))
    request_ids: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Một dòng `byModel[]` của hợp đồng."""
        row: dict[str, Any] = {
            "model": self.model,
            "via": self.via,
            **self.counts,
            "requestIds": list(self.request_ids),
        }
        if self.provider:
            row["providerType"] = self.provider
        return row


@dataclass(frozen=True)
class Call:
    """Một lần gọi LLM: số token API trả về, thời gian chờ, id của API."""

    model: str
    provider: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read: int = 0
    cache_creation: int = 0
    duration_ms: int = 0
    request_id: str = ""
    ok: bool = True


class Usage:
    """Usage cộng dồn của một lượt, an toàn luồng (agent có thể gọi LLM song song)."""

    def __init__(self, via: str = "direct") -> None:
        """via: `direct` (cách 2) hoặc `gateway` (cách 1)."""
        self.via = via
        self._rows: dict[tuple[str, str], ModelUsage] = {}
        self._lock = threading.Lock()

    def add(self, call: Call) -> None:
        """Cộng một lần gọi vào dòng của model đó."""
        with self._lock:
            key = (call.model, call.provider)
            row = self._rows.setdefault(
                key, ModelUsage(call.model, self.via, call.provider)
            )
            for name, value in (
                ("inputTokens", call.input_tokens),
                ("outputTokens", call.output_tokens),
                ("cacheReadTokens", call.cache_read),
                ("cacheCreationTokens", call.cache_creation),
                ("durationMs", call.duration_ms),
                ("calls" if call.ok else "failedCalls", 1),
            ):
                row.counts[name] += value
            if call.request_id and len(row.request_ids) < MAX_REQUEST_IDS:
                row.request_ids.append(call.request_id[:200])

    @property
    def calls(self) -> int:
        """Tổng số lần gọi thành công."""
        with self._lock:
            return sum(r.counts["calls"] for r in self._rows.values())

    @property
    def failed(self) -> int:
        """Tổng số lần gọi lỗi."""
        with self._lock:
            return sum(r.counts["failedCalls"] for r in self._rows.values())

    @property
    def empty(self) -> bool:
        """Chưa có lần gọi nào (kể cả lần lỗi)."""
        with self._lock:
            return not self._rows

    def to_dict(self) -> dict[str, Any]:
        """`Usage` của hợp đồng: tổng + `byModel`. costUsd = 0, nền tảng tự tính."""
        with self._lock:
            rows = [r.to_dict() for r in self._rows.values() if r.model]

        def total(name: str) -> int:
            """Tổng một trường số trên mọi dòng."""
            return sum(int(r[name]) for r in rows)

        return {
            "inputTokens": total("inputTokens"),
            "outputTokens": total("outputTokens"),
            "cacheReadTokens": total("cacheReadTokens"),
            "cacheCreationTokens": total("cacheCreationTokens"),
            "calls": total("calls"),
            "failedCalls": total("failedCalls"),
            "costUsd": 0,
            "models": sorted({r["model"] for r in rows}),
            "byModel": rows,
        }
