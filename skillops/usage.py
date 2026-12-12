"""Đếm token của từng lời gọi model theo hợp đồng A2A agent-a2a/v1 (≥ 1.3.0): `$defs/Usage`, `$defs/UsageByModel`.

Gắn `UsageCollector` làm callback LangChain của `SkillAgent`: mỗi lần deepagents gọi model, callback cộng
**đúng số API trả về** (không ước lượng, không đếm lại) theo model:

| Hợp đồng              | Anthropic Messages (`response_metadata["usage"]`, số thô) |
|-----------------------|-----------------------------------------------------------|
| `inputTokens`         | `input_tokens` (KHÔNG gồm cache)                          |
| `cacheReadTokens`     | `cache_read_input_tokens`                                 |
| `cacheCreationTokens` | `cache_creation_input_tokens`                             |
| `outputTokens`        | `output_tokens`                                           |
| `requestIds`          | `id` của message (`msg_…`)                                |

Không dùng `usage_metadata["input_tokens"]`: LangChain đã cộng token cache vào số đó.
Lần gọi lỗi (HTTP ≠ 2xx, hết thời gian) cộng vào `failedCalls`. Số liệu chỉ tăng (cộng dồn từ đầu lượt).
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from langchain_core.callbacks import BaseCallbackHandler

MAX_REQUEST_IDS = 500  # UsageByModel.requestIds maxItems
MAX_ROWS = 50  # Usage.byModel maxItems
TOKEN_KEYS = {  # trường hợp đồng ← trường usage thô của Anthropic
    "input": "input_tokens",
    "output": "output_tokens",
    "cache_read": "cache_read_input_tokens",
    "cache_creation": "cache_creation_input_tokens",
}
PRICE_KEYS = {"input": "input", "output": "output", "cache_read": "cacheRead", "cache_creation": "cacheWrite"}


@dataclass
class ModelUsage:  # pylint: disable=too-many-instance-attributes  # = các cột của UsageByModel
    """Một dòng byModel: số cộng dồn của một model."""

    model: str
    provider: str
    via: str
    calls: int = 0
    failed: int = 0
    input: int = 0
    output: int = 0
    cache_read: int = 0
    cache_creation: int = 0
    duration_ms: int = 0
    request_ids: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        row: dict[str, Any] = {
            "model": self.model,
            "via": self.via,
            "calls": self.calls,
            "failedCalls": self.failed,
            "inputTokens": self.input,
            "outputTokens": self.output,
            "cacheReadTokens": self.cache_read,
            "cacheCreationTokens": self.cache_creation,
            "durationMs": self.duration_ms,
            "requestIds": list(self.request_ids),
        }
        if self.provider:
            row["providerType"] = self.provider
        return row


def _price(prices: dict[str, dict[str, float]], model: str) -> dict[str, float] | None:
    """Giá theo model: khớp đúng tên, không thì khớp tiền tố dài nhất (vd `claude-sonnet-5-5` cho
    `claude-sonnet-5-5-20261201`)."""
    if model in prices:
        return prices[model]
    keys = [k for k in prices if model.startswith(k)]
    return prices[max(keys, key=len)] if keys else None


class UsageCollector(BaseCallbackHandler):
    """Callback LangChain đếm usage của một lượt chạy. An toàn luồng.

    usage = UsageCollector(model="claude-sonnet-5-5", provider="anthropic_api", via="direct", prices=...)
    SkillAgent(skill_dir, chat_model, callbacks=[usage]).invoke(text)
    usage.snapshot()   # dict theo $defs/Usage
    usage.cost_usd     # ước lượng theo bảng giá (USD / triệu token) — để agent tự giữ limits.costCapUsd

    `model` là model được yêu cầu: dùng làm tên dòng cho các lần gọi lỗi (API không trả model).
    `prices`: {model: {"input", "output", "cacheRead", "cacheWrite"}} USD / 1 triệu token; thiếu → cost_usd = 0.
    """

    raise_error = False  # lỗi trong callback không được làm hỏng lượt chạy

    def __init__(
        self,
        model: str,
        provider: str = "anthropic_api",
        via: str = "direct",
        prices: dict[str, dict[str, float]] | None = None,
    ):
        super().__init__()
        self.model, self.provider, self.via = model, provider, via
        self.prices = prices or {}
        self.last_error: BaseException | None = None
        self._rows: dict[str, ModelUsage] = {}
        self._started: dict[UUID, float] = {}
        self._lock = threading.Lock()

    # ---------- callback ----------
    def on_chat_model_start(self, serialized, messages, *, run_id: UUID, **kwargs: Any) -> None:
        self._started[run_id] = time.monotonic()

    def on_llm_start(self, serialized, prompts, *, run_id: UUID, **kwargs: Any) -> None:
        self._started[run_id] = time.monotonic()

    def on_llm_end(self, response, *, run_id: UUID, **kwargs: Any) -> None:
        ms = self._elapsed(run_id)
        gens = response.generations[0] if response.generations else []
        message = getattr(gens[0], "message", None) if gens else None
        meta = dict(getattr(message, "response_metadata", None) or {})
        llm_output = response.llm_output or {}
        raw = meta.get("usage") or llm_output.get("usage")
        if not isinstance(raw, dict):  # model không báo usage (vd model offline): không có gì để đếm
            return
        model = str(meta.get("model") or llm_output.get("model") or self.model)
        request_id = str(meta.get("id") or llm_output.get("id") or "")
        with self._lock:
            row = self._row(model)
            row.calls += 1
            row.duration_ms += ms
            for attr, key in TOKEN_KEYS.items():
                setattr(row, attr, getattr(row, attr) + int(raw.get(key) or 0))
            if request_id and len(row.request_ids) < MAX_REQUEST_IDS:
                row.request_ids.append(request_id[:200])

    def on_llm_error(self, error: BaseException, *, run_id: UUID, **kwargs: Any) -> None:
        ms = self._elapsed(run_id)
        with self._lock:
            row = self._row(self.model)
            row.failed += 1
            row.duration_ms += ms
            self.last_error = error

    # ---------- kết quả ----------
    @property
    def calls(self) -> int:
        return sum(r.calls for r in self._rows.values())

    @property
    def failed_calls(self) -> int:
        return sum(r.failed for r in self._rows.values())

    @property
    def used(self) -> bool:
        """Đã gọi AI lần nào chưa (kể cả lần lỗi) — error.json phải có usage khi đã gọi."""
        return bool(self.calls or self.failed_calls)

    @property
    def cost_usd(self) -> float:
        total = 0.0
        for row in list(self._rows.values()):
            price = _price(self.prices, row.model)
            if price:
                total += sum(getattr(row, attr) * float(price.get(key, 0)) for attr, key in PRICE_KEYS.items())
        return round(total / 1_000_000, 6)

    @property
    def priced(self) -> bool:
        """Có bảng giá cho model được yêu cầu không (không có thì không giữ được costCapUsd)."""
        return _price(self.prices, self.model) is not None

    def snapshot(self) -> dict[str, Any]:
        """Usage cộng dồn tới lúc gọi, đúng $defs/Usage (additionalProperties: false)."""
        with self._lock:
            rows = [r.to_dict() for r in list(self._rows.values())[:MAX_ROWS]]
        return {
            "inputTokens": sum(r["inputTokens"] for r in rows),
            "outputTokens": sum(r["outputTokens"] for r in rows),
            "cacheReadTokens": sum(r["cacheReadTokens"] for r in rows),
            "cacheCreationTokens": sum(r["cacheCreationTokens"] for r in rows),
            "calls": sum(r["calls"] for r in rows),
            "failedCalls": sum(r["failedCalls"] for r in rows),
            "costUsd": self.cost_usd,
            "models": sorted({r["model"] for r in rows}),
            "byModel": rows,
        }

    # ---------- nội bộ ----------
    def _elapsed(self, run_id: UUID) -> int:
        t0 = self._started.pop(run_id, None)
        return int((time.monotonic() - t0) * 1000) if t0 is not None else 0

    def _row(self, model: str) -> ModelUsage:
        if model not in self._rows:
            self._rows[model] = ModelUsage(model=model, provider=self.provider, via=self.via)
        return self._rows[model]
