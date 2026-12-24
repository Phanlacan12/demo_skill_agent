"""Tạo LLM theo provider cấu hình + adapter gọi Claude qua `claude -p` (subscription).

Mọi provider đều trả về một LangChain BaseChatModel, nên nodes.py dùng chung một cách gọi:
    get_llm().invoke(messages)                                                   -> AIMessage
    get_llm().with_structured_output(Schema, include_raw=True, method="json_schema").invoke(messages)
        -> {"raw": AIMessage, "parsed": Schema | None, "parsing_error": Exception | None}
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from langchain_core.language_models import BaseChatModel, LanguageModelInput
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import Runnable, RunnableLambda
from pydantic import BaseModel, SecretStr
from src.config import get_settings


@lru_cache
def get_llm() -> BaseChatModel:
    """Model chính: thẩm định tiêu chí, tóm tắt báo cáo."""
    s = get_settings()
    return _make_llm(s.llm_model, s.llm_effort)


@lru_cache
def get_aux_llm() -> BaseChatModel:
    """Model phụ, rẻ: đọc lướt tài liệu dài (tóm tắt section, trích sự kiện) và chọn section qua mục lục."""
    s = get_settings()
    return _make_llm(aux_model(), s.aux_llm_effort)


@lru_cache
def get_vision_llm() -> BaseChatModel:
    """Model đọc hình (sơ đồ)."""
    s = get_settings()
    return _make_llm(
        vision_model(),
        s.vision_llm_effort or (s.llm_effort if not s.vision_llm_model else None),
    )


def vision_model() -> str:
    s = get_settings()
    return s.vision_llm_model or s.llm_model


def aux_model() -> str:
    s = get_settings()
    if s.aux_llm_model:
        return s.aux_llm_model
    return (
        "claude-haiku-5-5"
        if s.llm_provider in ("anthropic", "claude_cli")
        else s.llm_model
    )


def _make_llm(model: str, effort: str | None) -> BaseChatModel:
    s = get_settings()
    if s.llm_provider == "anthropic":
        from langchain_anthropic import ChatAnthropic

        # Không truyền temperature: API Anthropic hiện tại trả 400 khi có temperature/top_p/top_k.
        # timeout/stop truyền rõ giá trị mặc định (None): mypy không đọc được default
        # khai báo dạng Field(None, alias=...) của ChatAnthropic.
        output_config = {"effort": effort} if effort else None
        if s.anthropic_api_key is None:
            # không cấu hình khoá: ChatAnthropic tự lấy ANTHROPIC_API_KEY / gateway
            return ChatAnthropic(
                model_name=model,
                max_tokens_to_sample=s.llm_max_tokens,
                timeout=None,
                stop=None,
                output_config=output_config,
            )
        return ChatAnthropic(
            model_name=model,
            max_tokens_to_sample=s.llm_max_tokens,
            timeout=None,
            stop=None,
            api_key=SecretStr(s.anthropic_api_key),
            output_config=output_config,
        )
    if s.llm_provider == "claude_cli":
        return ClaudeCLIChatModel(
            model=model,
            effort=effort,
            cli_path=s.claude_cli_path,
            timeout_s=s.claude_cli_timeout_s,
        )
    from langchain_openai import ChatOpenAI

    return ChatOpenAI(
        model=model,
        temperature=s.llm_temperature,
        max_tokens=s.llm_max_tokens,
        api_key=s.openai_api_key,
        base_url=s.openai_base_url or None,
    )


@dataclass(frozen=True)
class RunLlm:
    """LLM của MỘT lượt chạy, do bên gọi dựng sẵn (VD service A2A: model theo kết nối AI của từng lệnh).

    Đặt vào state["llm_run"] thì các node dùng các model này thay cho get_llm() / Settings toàn cục, nên nhiều lượt
    với khoá / model khác nhau chạy song song được trong một tiến trình. vision=None: không đọc hình.
    """

    main: Any
    provider: str  # anthropic | claude_cli | openai
    model: str
    aux: Any = None  # None -> dùng main
    aux_model: str | None = None
    vision: Any = None
    vision_model: str | None = None
    prompt_cache: bool = True

    def for_role(self, role: str) -> tuple[Any, str]:
        """(model, tên model) cho role main | aux | vision."""
        if role == "aux" and self.aux is not None:
            return self.aux, self.aux_model or self.model
        if role == "vision" and self.vision is not None:
            return self.vision, self.vision_model or self.model
        return self.main, self.model

    @property
    def cache(self) -> bool:
        return self.provider == "anthropic" and self.prompt_cache


def cache_enabled() -> bool:
    s = get_settings()
    return s.llm_provider == "anthropic" and s.prompt_cache


def system_message(text: str, cache: bool | None = None) -> SystemMessage:
    """System prompt; với provider anthropic gắn cache_control để cache vai trò + giao thức (cố định theo agent).
    cache=None: theo cấu hình toàn cục (cache_enabled())."""
    if cache_enabled() if cache is None else cache:
        return SystemMessage(
            content=[
                {"type": "text", "text": text, "cache_control": {"type": "ephemeral"}}
            ]
        )
    return SystemMessage(content=text)


def user_message(stable: str, volatile: str, cache: bool | None = None) -> HumanMessage:
    """User message 2 phần: `stable` (tài liệu, giống nhau giữa các lời gọi) đứng trước và được đánh dấu cache;
    `volatile` (tiêu chí của batch) đứng sau. Prompt caching là khớp tiền tố nên thứ tự này là bắt buộc.
    """
    if cache_enabled() if cache is None else cache:
        return HumanMessage(
            content=[
                {
                    "type": "text",
                    "text": stable,
                    "cache_control": {"type": "ephemeral"},
                },
                {"type": "text", "text": volatile},
            ]
        )
    return HumanMessage(content=f"{stable}\n\n{volatile}")


# ---------------------------------------------------------------- claude -p (subscription)

# Biến môi trường KHÔNG chuyển cho tiến trình con:
# - ANTHROPIC_API_KEY / ANTHROPIC_AUTH_TOKEN: nếu có, Claude Code dùng chúng thay vì subscription
#   -> lặng lẽ tính tiền API. Mục đích của provider này là dùng subscription.
# - CLAUDECODE: đánh dấu đang chạy bên trong một phiên Claude Code khác.
_STRIPPED_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDECODE")


class ClaudeCLIChatModel(BaseChatModel):
    """Gọi `claude -p` một lượt, không tool, không session, không hook/MCP/CLAUDE.md của máy.

    Không dùng `--bare` vì chế độ đó bỏ qua đăng nhập subscription.
    Mỗi lần gọi chạy trong một thư mục tạm rỗng để không nạp cấu hình của repo nào.
    """

    model: str
    effort: str | None = None
    cli_path: str = "claude"
    timeout_s: int = 600

    @property
    def _llm_type(self) -> str:
        return "claude-cli"

    @property
    def _identifying_params(self) -> dict[str, Any]:
        return {"model": self.model, "effort": self.effort}

    def _generate(
        self, messages: list[BaseMessage], stop=None, run_manager=None, **kwargs: Any
    ) -> ChatResult:
        system = "\n\n".join(_text(m) for m in messages if m.type == "system")
        user = "\n\n".join(_text(m) for m in messages if m.type != "system")
        data = self._run(system, user, kwargs.get("json_schema"))
        return ChatResult(generations=[ChatGeneration(message=_to_ai_message(data))])

    def with_structured_output(
        self,
        schema: dict[str, Any] | type,
        *,
        include_raw: bool = False,
        **kwargs: Any,
    ) -> Runnable[LanguageModelInput, dict[str, Any] | BaseModel]:
        """Dùng --json-schema của Claude Code; kết quả nằm ở trường structured_output.

        Chỉ hỗ trợ schema là lớp pydantic BaseModel.
        """
        if not (isinstance(schema, type) and issubclass(schema, BaseModel)):
            raise TypeError(
                f"ClaudeCLIChatModel chỉ hỗ trợ schema là lớp pydantic, nhận {schema!r}"
            )
        model_cls: type[BaseModel] = schema

        def parse(msg: AIMessage) -> dict[str, Any] | BaseModel:
            so = msg.additional_kwargs.get("structured_output")
            try:
                if so is None:
                    raise ValueError(
                        f"claude -p không trả structured_output (stop_reason="
                        f"{msg.response_metadata.get('stop_reason')})"
                    )
                parsed = model_cls.model_validate(so)
            except Exception as e:
                if not include_raw:
                    raise
                return {"raw": msg, "parsed": None, "parsing_error": e}
            return (
                {"raw": msg, "parsed": parsed, "parsing_error": None}
                if include_raw
                else parsed
            )

        return self.bind(json_schema=model_cls.model_json_schema()) | RunnableLambda(
            parse
        )

    def _command(self, system: str, json_schema: dict | None) -> list[str]:
        cmd = [
            self.cli_path,
            "-p",
            "--output-format",
            "json",
            "--model",
            self.model,
            "--system-prompt",
            system,
            "--tools",
            "",  # không cho dùng tool: chỉ đọc nội dung trong prompt
            "--strict-mcp-config",  # không nạp MCP server nào
            "--setting-sources",
            "",  # không nạp settings user/project/local
            "--settings",
            '{"disableAllHooks": true}',
            "--no-session-persistence",
        ]
        if self.effort:
            cmd += ["--effort", self.effort]
        if json_schema:
            cmd += ["--json-schema", json.dumps(json_schema, ensure_ascii=False)]
        return cmd

    def _run(self, system: str, user: str, json_schema: dict | None) -> dict:
        env = {k: v for k, v in os.environ.items() if k not in _STRIPPED_ENV}
        with tempfile.TemporaryDirectory(prefix="doc-audit-claude-") as cwd:
            try:
                # check=False: lỗi được đọc từ JSON trên stdout (Claude Code in lỗi vào trường result)
                proc = subprocess.run(
                    self._command(system, json_schema),
                    input=user,
                    cwd=cwd,
                    env=env,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=self.timeout_s,
                    check=False,
                )  # Windows: mặc định cp1252
            except FileNotFoundError as e:
                raise RuntimeError(
                    f"Không tìm thấy Claude Code CLI '{self.cli_path}'. "
                    "Cài Claude Code và đăng nhập (`claude` -> /login)."
                ) from e
        try:
            data = json.loads(proc.stdout)
        except json.JSONDecodeError as e:
            raise RuntimeError(
                f"claude -p exit {proc.returncode}: {(proc.stderr or proc.stdout)[:500]}"
            ) from e
        if proc.returncode != 0 or data.get("is_error"):
            raise RuntimeError(
                f"claude -p lỗi ({data.get('subtype')}, api_status="
                f"{data.get('api_error_status')}): {str(data.get('result'))[:500]}"
            )
        return data


def _text(m: BaseMessage) -> str:
    if isinstance(m.content, str):
        return m.content
    return "".join(
        b.get("text", "") if isinstance(b, dict) else str(b) for b in m.content
    )


def _to_ai_message(data: dict) -> AIMessage:
    u = data.get("usage") or {}
    cache_read = u.get("cache_read_input_tokens", 0) or 0
    cache_creation = u.get("cache_creation_input_tokens", 0) or 0
    input_tokens = (u.get("input_tokens", 0) or 0) + cache_read + cache_creation
    output_tokens = u.get("output_tokens", 0) or 0
    return AIMessage(
        content=data.get("result") or "",
        additional_kwargs={"structured_output": data.get("structured_output")},
        response_metadata={
            "provider": "claude_cli",
            "session_id": data.get("session_id"),
            "stop_reason": data.get("stop_reason"),
            "num_turns": data.get("num_turns"),
            "duration_ms": data.get("duration_ms"),
            # ước tính phía client theo giá API; với subscription không bị tính tiền theo số này
            "total_cost_usd": data.get("total_cost_usd"),
            "model_usage": data.get("modelUsage"),
        },
        usage_metadata={
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "total_tokens": input_tokens + output_tokens,
            "input_token_details": {
                "cache_read": cache_read,
                "cache_creation": cache_creation,
            },
        },
    )
