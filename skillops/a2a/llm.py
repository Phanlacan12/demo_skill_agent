"""LLM của một lượt theo cách 2 `direct` (hợp đồng A2A 1.1.0–1.5.0, Q3 của
docs/chuan-hoa-a2a.md).

Nền tảng giao trong `directLlm` của lệnh: providerType, model, modelAllowlist,
maxOutputTokens, baseUrl, credential (phong bì cho khoá công khai trong card).
`DirectLlmFactory(ctx)` mở phong bì, kiểm, rồi dựng chat model LangChain cho đúng
lượt đó:

    anthropic_api  ChatAnthropic(api_key, base_url, model, max_tokens)
    claude_cli     ClaudeCliChatModel; token chỉ đặt vào môi trường của tiến trình
                   con (sk-ant-oat… -> CLAUDE_CODE_OAUTH_TOKEN, khác ->
                   ANTHROPIC_API_KEY), không thừa hưởng đăng nhập của máy

Lỗi theo hợp đồng: lệnh không mang kết nối dùng được -> AGT-004 (`need_ai_key`);
nhà cung cấp từ chối khoá -> AGT-003 (`bad_ai_key`, qua `AUTH_ERRORS`). Mỗi lần gọi
được `UsageCallback` cộng vào usage của lượt (requestIds, durationMs, lần lỗi) và
báo kèm callback tiến độ.
"""

from __future__ import annotations

import time
from functools import cache, cached_property
from typing import TYPE_CHECKING, Any
from uuid import UUID

from langchain_core.callbacks import BaseCallbackHandler

from skillops.a2a.envelope import DirectKey
from skillops.a2a.errors import invalid_command, need_ai_key
from skillops.a2a.usage import Call, Usage
from skillops.claude_cli import ClaudeCliAuthError
from skillops.utils import LogManager

if TYPE_CHECKING:
    from skillops.a2a.runtime import RunContext

log = LogManager().get_logger(__name__)

PROVIDERS = ("anthropic_api", "claude_cli")
DEFAULT_MAX_OUTPUT_TOKENS = 8192
OAUTH_PREFIX = "sk-ant-oat"


def auth_errors() -> tuple[type[BaseException], ...]:
    """Lớp lỗi "nhà cung cấp từ chối khoá" (-> AGT-003)."""
    errors: list[type[BaseException]] = [ClaudeCliAuthError]
    try:
        import anthropic
    except ImportError:
        return tuple(errors)
    return (*errors, anthropic.AuthenticationError, anthropic.PermissionDeniedError)


AUTH_ERRORS = auth_errors()


class UsageCallback(BaseCallbackHandler):
    """Cộng usage mà API trả về ở mỗi lượt model vào Usage của lượt chạy."""

    def __init__(
        self, usage: Usage, provider: str, model: str, report: Any = None
    ) -> None:
        """report(): gọi sau mỗi lần gọi (gửi usage cộng dồn trong callback)."""
        super().__init__()
        self.usage = usage
        self.provider = provider
        self.model = model
        self.report = report
        self._started: dict[UUID, float] = {}

    def on_chat_model_start(
        self, serialized: Any, messages: Any, *, run_id: UUID, **kwargs: Any
    ) -> None:
        """Ghi thời điểm bắt đầu lời gọi."""
        self._started[run_id] = time.perf_counter()

    def on_llm_start(
        self, serialized: Any, prompts: Any, *, run_id: UUID, **kwargs: Any
    ) -> None:
        """Như on_chat_model_start (model không phải chat)."""
        self._started[run_id] = time.perf_counter()

    def _elapsed(self, run_id: UUID) -> int:
        """Mili giây từ lúc bắt đầu lời gọi."""
        t0 = self._started.pop(run_id, None)
        return round((time.perf_counter() - t0) * 1000) if t0 else 0

    def on_llm_end(self, response: Any, *, run_id: UUID, **kwargs: Any) -> None:
        """Lời gọi thành công: số token đúng như API trả về, id của API."""
        ms = self._elapsed(run_id)
        for gens in response.generations:
            for gen in gens:
                self.usage.add(self.call_of(getattr(gen, "message", None), ms))
        self._report()

    def on_llm_error(
        self, error: BaseException, *, run_id: UUID, **kwargs: Any
    ) -> None:
        """Lời gọi lỗi: đếm failedCalls."""
        self.usage.add(
            Call(self.model, self.provider, duration_ms=self._elapsed(run_id), ok=False)
        )
        self._report()

    def call_of(self, message: Any, ms: int) -> Call:
        """Call từ AIMessage (usage_metadata của LangChain: input gồm cả cache)."""
        meta = getattr(message, "usage_metadata", None) or {}
        details = meta.get("input_token_details") or {}
        cache_read = int(details.get("cache_read") or 0)
        cache_new = int(details.get("cache_creation") or 0)
        resp = getattr(message, "response_metadata", None) or {}
        return Call(
            model=str(resp.get("model") or resp.get("model_name") or self.model),
            provider=self.provider,
            input_tokens=max(
                0, int(meta.get("input_tokens") or 0) - cache_read - cache_new
            ),
            output_tokens=int(meta.get("output_tokens") or 0),
            cache_read=cache_read,
            cache_creation=cache_new,
            duration_ms=ms,
            request_id=str(resp.get("id") or ""),
        )

    def _report(self) -> None:
        """Gửi usage cộng dồn (nếu có kênh báo)."""
        if self.report is not None:
            self.report()


@cache
def _chat_anthropic() -> type:
    """ChatAnthropic gửi khoá bằng `x-api-key` (hợp đồng B5).

    SDK anthropic bản mới gửi `Authorization: Bearer`; baseUrl của kết nối AI có thể
    là proxy chỉ đọc `x-api-key`. Nạp trễ: langchain_anthropic nặng.
    """
    from anthropic import Omit
    from langchain_anthropic import ChatAnthropic

    class XApiKeyChatAnthropic(ChatAnthropic):
        """Chỉ đổi header xác thực."""

        @cached_property
        def _client_params(self) -> dict[str, Any]:
            """Tham số client: thêm x-api-key, bỏ Authorization."""
            params = dict(super()._client_params)
            params["default_headers"] = {
                **(params.get("default_headers") or {}),
                "x-api-key": self.anthropic_api_key.get_secret_value(),
                "Authorization": Omit(),
            }
            return params

    return XApiKeyChatAnthropic


class DirectLlmFactory:
    """Dựng chat model của một lượt từ `directLlm` (cách 2)."""

    def __init__(
        self,
        key: DirectKey,
        providers: tuple[str, ...] = PROVIDERS,
        max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS,
        cli_path: str = "claude",
    ) -> None:
        """key: khoá bí mật của agent; providers: providerTypes khai trong card;
        max_output_tokens: trần của agent (lấy số nhỏ hơn với directLlm)."""
        self.key = key
        self.providers = providers
        self.max_output_tokens = max_output_tokens
        self.cli_path = cli_path

    def __call__(self, ctx: RunContext) -> Any:
        """Chat model của lượt; AgentError nếu lệnh không mang kết nối dùng được."""
        direct = ctx.cmd.direct_llm
        if not direct or not direct.get("credential"):
            raise need_ai_key("Lệnh không mang kết nối AI (directLlm.credential)")
        provider = str(direct.get("providerType") or "")
        if provider not in self.providers:
            raise need_ai_key(f"Agent không nhận loại kết nối AI {provider!r}")
        model = str(direct.get("model") or "")
        allow = direct.get("modelAllowlist") or []
        if not model or (allow and model not in allow):
            raise invalid_command(f"Model {model!r} không thuộc kết nối AI của lượt")
        secret = str(self.key.open(direct["credential"], ctx.cmd.bind)["apiKey"])
        cap = int(direct.get("maxOutputTokens") or self.max_output_tokens)
        max_tokens = min(cap, self.max_output_tokens)
        callback = UsageCallback(ctx.usage, provider, model, ctx.report_usage)
        log.info(
            "a2a.llm.ready",
            "Dựng LLM của lượt",
            provider=provider,
            model=model,
            max_tokens=max_tokens,
            connection=direct.get("connectionId"),
        )
        if provider == "claude_cli":
            return self._claude_cli(model, secret, callback)
        return self._anthropic(direct, model, secret, max_tokens, callback)

    @staticmethod
    def _anthropic(
        direct: dict[str, Any],
        model: str,
        secret: str,
        max_tokens: int,
        callback: UsageCallback,
    ) -> Any:
        """ChatAnthropic gọi Messages API của nhà cung cấp."""
        kwargs: dict[str, Any] = {
            "model": model,
            "api_key": secret,
            "max_tokens": max_tokens,
            "max_retries": 2,
            "callbacks": [callback],
        }
        if direct.get("baseUrl"):
            kwargs["base_url"] = str(direct["baseUrl"])
        return _chat_anthropic()(**kwargs)

    def _claude_cli(self, model: str, secret: str, callback: UsageCallback) -> Any:
        """ClaudeCliChatModel với token riêng của lượt."""
        from skillops.claude_cli import ClaudeCliChatModel

        var = (
            "CLAUDE_CODE_OAUTH_TOKEN"
            if secret.startswith(OAUTH_PREFIX)
            else ("ANTHROPIC_API_KEY")
        )
        return ClaudeCliChatModel(
            model=model,
            cli_path=self.cli_path,
            env={var: secret},
            callbacks=[callback],
        )


class FixedLlmFactory:
    """LLM cố định cho mọi lượt (eval, `serve` thử): không cần directLlm.

    model: chat model LangChain đã dựng (vd model đã eval của agent); usage của
    lượt vẫn được đếm qua UsageCallback.
    """

    def __init__(self, model: Any, provider: str = "local") -> None:
        """model: chat model dùng chung; provider: nhãn ghi vào usage."""
        self.model = model
        self.provider = provider

    def __call__(self, ctx: RunContext) -> Any:
        """Bản sao của model kèm callback đếm usage của lượt (model không phải
        chat model LangChain, vd tên model: trả nguyên)."""
        if not hasattr(self.model, "model_copy") or not hasattr(
            self.model, "callbacks"
        ):
            return self.model
        name = str(getattr(self.model, "model", "") or self.provider)
        callback = UsageCallback(ctx.usage, self.provider, name, ctx.report_usage)
        return self.model.model_copy(update={"callbacks": [callback]})
