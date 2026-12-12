"""B5: agent tự gọi API của nhà cung cấp AI (cách 2, `llmAccess.modes: [direct]`), không qua LLM gateway.

Mỗi lượt chạy dựng một `ChatAnthropic` từ `directLlm` của lệnh `ar.run.v1` cho deepagents:
- khoá API lấy từ phong bì `directLlm.credential` (DirectKey kiểm keyId / commandId / agentCode / agentVersion / exp);
- model phải thuộc `modelAllowlist`; `max_tokens` ≤ `maxOutputTokens`;
- `max_retries=0`: mọi lần gọi lỗi đều qua callback (đếm `failedCalls`); thử lại do use case làm, theo `retry-after`.
Khoá chỉ nằm trong đối tượng model của lượt: không đặt vào biến môi trường, không log.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from skillops.a2a.domain import invalid_command, need_ai_key
from skillops.a2a.infrastructure import DirectKey

ANTHROPIC_URL = "https://api.anthropic.com"
PROVIDERS = ("anthropic_api",)
TRANSIENT_STATUS = {408, 409, 429, 500, 502, 503, 504, 529}


@dataclass(frozen=True)
class TaskModel:
    """Model của một lượt: `chat` cho SkillAgent, `name` = model yêu cầu, `provider` = providerType của kết nối AI."""

    chat: Any
    name: str
    provider: str


class DirectModels:
    """Lệnh ar.run.v1 → model LangChain gọi thẳng nhà cung cấp."""

    def __init__(
        self,
        key: DirectKey,
        providers: tuple[str, ...] = PROVIDERS,
        max_output_tokens: int = 8192,
        timeout: float = 120.0,
    ):
        self.key, self.providers = key, providers
        self.max_output_tokens, self.timeout = max_output_tokens, timeout

    def for_task(self, cmd) -> TaskModel:
        if cmd.execution:  # B4 (gateway) không dùng: card chỉ khai [direct]
            raise invalid_command("command carries execution (LLM gateway) but the agent declares direct only")
        direct = cmd.direct_llm
        if not direct or not direct.get("credential"):
            raise need_ai_key("command has no directLlm credential (no usable AI connection was delivered)")
        provider = str(direct.get("providerType") or "")
        if provider not in self.providers:
            raise need_ai_key(f"AI connection type {provider or '?'} is not supported by this agent")
        model = str(direct.get("model") or "")
        allow = [str(m) for m in direct.get("modelAllowlist") or []]
        if not model or (allow and model not in allow):
            raise invalid_command("model is not in the modelAllowlist of the AI connection")
        cap = int(direct.get("maxOutputTokens") or 0)
        max_tokens = min(self.max_output_tokens, cap) if cap else self.max_output_tokens
        api_key = str(self.key.open(direct["credential"], cmd.bind)["apiKey"])

        from langchain_anthropic import ChatAnthropic  # import trễ: nặng, chỉ cần khi có lượt chạy

        params: dict[str, Any] = {  # tên tham số theo alias của ChatAnthropic (mypy không đọc được alias pydantic)
            "model": model,
            "api_key": api_key,
            "base_url": str(direct.get("baseUrl") or ANTHROPIC_URL).rstrip("/"),
            "max_tokens": max_tokens,
            "max_retries": 0,
            "default_request_timeout": self.timeout,
        }
        return TaskModel(chat=ChatAnthropic(**params), name=model, provider=provider)

    @staticmethod
    def classify(error: BaseException) -> tuple[str, float | None]:
        """Lỗi khi gọi nhà cung cấp → (loại, giây chờ theo retry-after).

        loại: "auth" (401 / 403) · "transient" (429, 5xx, 529, mất kết nối, hết thời gian) · "other".
        """
        status = getattr(error, "status_code", None)
        response = getattr(error, "response", None)
        headers = getattr(response, "headers", None) or {}
        raw: Any = headers.get("retry-after")
        try:
            retry_after = float(raw) if raw not in (None, "") else None
        except (TypeError, ValueError):
            retry_after = None
        if status in (401, 403):
            return "auth", None
        if status in TRANSIENT_STATUS:
            return "transient", retry_after
        name = type(error).__name__
        if status is None and name in ("APIConnectionError", "APITimeoutError", "ConnectError", "ReadTimeout"):
            return "transient", None
        return "other", None
