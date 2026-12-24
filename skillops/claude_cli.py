"""Gọi Claude qua lệnh `claude -p` (Claude Code CLI đã đăng nhập, không cần API key).

Hai lớp:
- `ClaudeCli`: một lời gọi `claude -p` -> JSON theo schema (`--json-schema`), có
  retry, cache theo nội dung lời gọi, cộng dồn chi phí.
- `ClaudeCliChatModel`: chat model LangChain bọc `ClaudeCli`, để `create_deep_agent`
  dùng như mọi model khác. Tool của Claude Code bị tắt (`--tools ""`): Claude chỉ
  ĐỀ XUẤT tool call (trong JSON trả về), deepagent chạy tool qua backend của nó
  (sandbox `SkillScriptBackend`), rồi gửi kết quả lại ở lượt sau.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
import threading
import uuid
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypedDict

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.messages.ai import InputTokenDetails, UsageMetadata
from langchain_core.messages.tool import tool_call_chunk
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from langchain_core.runnables import RunnableLambda
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr

from skillops.utils import LogManager, StructLogger

log = LogManager().get_logger(__name__)

# biến môi trường giữ lại cho tiến trình con khi lời gọi mang đăng nhập riêng (env)
CLI_BASE_ENV = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "CLAUDE_CONFIG_DIR")
AUTH_PATTERN = re.compile(
    r"401|403|invalid api key|authentication|oauth token|not logged in|/login",
    re.IGNORECASE,
)


class ClaudeCliAuthError(RuntimeError):
    """Claude CLI từ chối đăng nhập / token (không thử lại)."""


@dataclass
class CliOptions:
    """Cách chạy `claude -p` của một ClaudeCli.

    cli_path:   lệnh claude; timeout_s: giới hạn giây của mỗi lời gọi;
    extra_args: tham số thêm cho claude -p;
    tools:      tool CÓ SẴN của Claude Code được dùng (vd ("Read", "Grep")); mặc
                định () = tắt hết, Claude chỉ trả lời;
    retries:    số lần thử mỗi lời gọi (tối thiểu 1).
    """

    cli_path: str = "claude"
    timeout_s: int = 600
    extra_args: Sequence[str] = ()
    tools: Sequence[str] = ()
    retries: int = 3

    def __post_init__(self) -> None:
        """Chuẩn hoá: tham số thành tuple chuỗi, retries tối thiểu 1."""
        self.extra_args = tuple(str(a) for a in self.extra_args)
        self.tools = tuple(self.tools)
        self.retries = max(1, self.retries)


class CallMeta(TypedDict):
    """Thông tin của CHÍNH một lời gọi (ClaudeCli.call_full)."""

    usage: UsageMetadata | None
    cost_usd: float
    cached: bool
    request_id: str


class ClaudeCli:
    """Một lời gọi `claude -p`: prompt qua stdin, đầu ra JSON theo schema.

    model:   tên/alias của claude CLI (sonnet, opus, haiku, tên đầy đủ); None: model
             mặc định của tài khoản.
    options: cách chạy claude -p (CliOptions: lệnh, timeout, tham số thêm, tool có
             sẵn, số lần thử); mặc định: CliOptions().
    cache_dir: cache kết quả theo (model, system, prompt, schema, tools); chạy lại
             không tốn thêm. None: không cache. File cache lưu kèm token usage và chi
             phí của lời gọi gốc; file cache cũ (chưa có usage) được gọi lại một lần.

    env:     biến môi trường đăng nhập RIÊNG của lời gọi (vd {"ANTHROPIC_API_KEY":
             ...} mở từ directLlm); có env thì tiến trình con chỉ nhận CLI_BASE_ENV +
             env, không thừa hưởng đăng nhập của máy. None: dùng môi trường hiện tại.

    Sau mỗi lời gọi: `last_usage` (input / output / total token, input gồm cả cache
    read / creation của Anthropic), `last_cost_usd` (0 khi lấy từ cache),
    `last_cached`, `last_request_id` (session_id của lần chạy).
    """

    CACHE_FORMAT = 2

    def __init__(
        self,
        model: str | None = None,
        *,
        options: CliOptions | None = None,
        cache_dir: str | Path | None = None,
        env: Mapping[str, str] | None = None,
    ):
        """Xem docstring của lớp."""
        self.env = dict(env) if env is not None else None
        self.last_request_id = ""
        self.model = model
        self.options = options or CliOptions()
        self.cache_dir = Path(cache_dir) if cache_dir else None
        self.last_cost_usd = 0.0
        self.total_cost_usd = 0.0
        self.last_usage: UsageMetadata | None = None
        self.last_cached = False
        self._lock = threading.Lock()
        if self.cache_dir:
            self.cache_dir.mkdir(parents=True, exist_ok=True)

    def command(self, system: str, schema: dict[str, Any]) -> list[str]:
        """Lệnh claude -p (prompt đi qua stdin, không lưu session)."""
        cmd = [self.options.cli_path, "-p"]
        if self.model:
            cmd += ["--model", self.model]
        return [
            *cmd,
            "--output-format",
            "json",
            "--json-schema",
            json.dumps(schema, ensure_ascii=False),
            "--system-prompt",
            system,
            "--tools",
            ",".join(self.options.tools),
            "--no-session-persistence",
            *self.options.extra_args,
        ]

    @classmethod
    def parse(cls, stdout: str) -> tuple[dict[str, Any], float]:
        """stdout của --output-format json -> (kết quả theo schema, chi phí USD)."""
        data, cost, _ = cls.parse_full(stdout)
        return data, cost

    @staticmethod
    def token_usage(raw: Any) -> UsageMetadata | None:
        """`usage` của claude -p -> usage_metadata của LangChain (None nếu không có).

        input_tokens gồm cả token đọc / ghi prompt cache của Anthropic (chi tiết ở
        input_token_details), để tổng token phản ánh đúng lượng prompt model xử lý.
        """
        if not isinstance(raw, dict):
            return None
        cache_read = int(raw.get("cache_read_input_tokens") or 0)
        cache_new = int(raw.get("cache_creation_input_tokens") or 0)
        inp = int(raw.get("input_tokens") or 0) + cache_read + cache_new
        out = int(raw.get("output_tokens") or 0)
        return {
            "input_tokens": inp,
            "output_tokens": out,
            "total_tokens": inp + out,
            "input_token_details": {
                "cache_read": cache_read,
                "cache_creation": cache_new,
            },
        }

    @staticmethod
    def cached_usage(raw: Any) -> UsageMetadata | None:
        """usage lưu trong file cache (đã ở dạng usage_metadata, xem token_usage)."""
        if not isinstance(raw, dict):
            return None
        usage = UsageMetadata(
            input_tokens=int(raw.get("input_tokens") or 0),
            output_tokens=int(raw.get("output_tokens") or 0),
            total_tokens=int(raw.get("total_tokens") or 0),
        )
        details = raw.get("input_token_details")
        if isinstance(details, dict):
            usage["input_token_details"] = InputTokenDetails(
                cache_read=int(details.get("cache_read") or 0),
                cache_creation=int(details.get("cache_creation") or 0),
            )
        return usage

    @classmethod
    def parse_full(
        cls, stdout: str
    ) -> tuple[dict[str, Any], float, UsageMetadata | None]:
        """stdout -> (kết quả theo schema, chi phí USD, token usage)."""
        outer = json.loads(stdout)
        if outer.get("is_error"):
            detail = str(outer.get("result"))[:300]
            if AUTH_PATTERN.search(detail):
                raise ClaudeCliAuthError(f"claude CLI lỗi đăng nhập: {detail}")
            raise RuntimeError(f"claude CLI lỗi: {detail}")
        data = outer.get("structured_output")
        if not isinstance(data, dict):
            match = re.search(r"\{.*\}", str(outer.get("result", "")), re.S)
            try:
                data = json.loads(match.group(0)) if match else None
            except json.JSONDecodeError:
                data = None
        if not isinstance(data, dict):
            raise RuntimeError("claude CLI không trả JSON theo schema")
        cost = float(outer.get("total_cost_usd") or 0.0)
        return data, cost, cls.token_usage(outer.get("usage"))

    def child_env(self) -> dict[str, str] | None:
        """Môi trường của tiến trình con: None (thừa hưởng) hoặc CLI_BASE_ENV + env."""
        if self.env is None:
            return None
        base = {k: os.environ[k] for k in CLI_BASE_ENV if os.environ.get(k)}
        return {**base, **self.env}

    def cache_file(self, system: str, prompt: str, schema: dict) -> Path | None:
        """File cache của lời gọi (None khi không cache)."""
        if self.cache_dir is None:
            return None
        key = json.dumps(
            [self.model, system, prompt, schema, list(self.options.tools)],
            sort_keys=True,
        )
        return self.cache_dir / f"{hashlib.sha256(key.encode()).hexdigest()}.json"

    def call(self, system: str, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
        """Gọi claude -p, trả dict theo schema; thử lại `retries` lần khi lỗi.

        Ghi `last_*` của lời gọi; nhiều luồng dùng chung một client thì đọc
        thông tin của đúng lời gọi bằng `call_full`."""
        data, meta = self.call_full(system, prompt, schema)
        with self._lock:
            self.last_cost_usd = meta["cost_usd"]
            self.last_usage, self.last_cached = meta["usage"], meta["cached"]
            self.last_request_id = meta["request_id"]
        return data

    def call_full(
        self, system: str, prompt: str, schema: dict[str, Any]
    ) -> tuple[dict[str, Any], CallMeta]:
        """(dict theo schema, CallMeta của CHÍNH lời gọi này)."""
        cached = self.cache_file(system, prompt, schema)
        if cached is not None and cached.is_file():
            entry = json.loads(cached.read_text(encoding="utf-8"))
            # định dạng cũ (chỉ có kết quả, thiếu token): gọi lại một lần để bổ sung
            if isinstance(entry, dict) and entry.get("_cache") == self.CACHE_FORMAT:
                usage = self.cached_usage(entry.get("usage"))
                meta = CallMeta(usage=usage, cost_usd=0.0, cached=True, request_id="")
                return dict(entry["data"]), meta
        last: Exception | None = None
        for attempt in range(1, self.options.retries + 1):
            try:
                # thư mục tạm rỗng: Claude Code không nạp CLAUDE.md / settings của repo
                with tempfile.TemporaryDirectory(prefix="skillops_cli_") as cwd:
                    proc = subprocess.run(
                        self.command(system, schema),
                        input=prompt,
                        cwd=cwd,
                        capture_output=True,
                        text=True,
                        timeout=self.options.timeout_s,
                        check=False,
                        env=self.child_env(),
                    )
                data, cost, usage = self.parse_full(proc.stdout)
                request_id = str(json.loads(proc.stdout).get("session_id") or "")
            except ClaudeCliAuthError:
                raise
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as e:
                last = e
                log.warning(
                    "claude_cli.call.failed",
                    "Gọi claude CLI lỗi, thử lại",
                    attempt=attempt,
                    model=self.model,
                    error=StructLogger.preview(str(e), 300),
                )
                continue
            with self._lock:
                self.total_cost_usd += cost
            meta = CallMeta(
                usage=usage, cost_usd=cost, cached=False, request_id=request_id
            )
            if cached is not None:
                entry = {
                    "_cache": self.CACHE_FORMAT,
                    "data": data,
                    "usage": usage,
                    "cost_usd": cost,
                }
                cached.write_text(json.dumps(entry, ensure_ascii=False), "utf-8")
            return data, meta
        retries = self.options.retries
        raise RuntimeError(f"Gọi claude CLI thất bại sau {retries} lần: {last}")


def one_chunk(result: ChatResult) -> Iterator[ChatGenerationChunk]:
    """`_stream` của model không stream thật (trả một lần): cả câu trả lời của
    `result` trong một chunk, giữ usage, metadata và tool call (thành tool_call_chunks).
    """
    msg = result.generations[0].message
    calls = msg.tool_calls if isinstance(msg, AIMessage) else []
    chunk = AIMessageChunk(
        content=msg.content,
        additional_kwargs=msg.additional_kwargs,
        response_metadata=msg.response_metadata,
        usage_metadata=msg.usage_metadata if isinstance(msg, AIMessage) else None,
        tool_call_chunks=[
            tool_call_chunk(
                name=c["name"],
                args=json.dumps(c["args"], ensure_ascii=False),
                id=c["id"],
                index=i,
            )
            for i, c in enumerate(calls)
        ],
        id=msg.id,
    )
    yield ChatGenerationChunk(message=chunk)


TOOL_PROTOCOL = """

# Gọi tool

Bạn có các tool bên dưới và NÊN dùng chúng: làm theo hướng dẫn ở trên (vd đọc
SKILL.md của skill phù hợp bằng read_file, rồi làm đúng các bước nó chỉ) thay vì tự
trả lời.

QUAN TRỌNG: trong phiên này KHÔNG gọi tool trực tiếp được (gọi trực tiếp sẽ lỗi
"No such tool available"). Cách DUY NHẤT để dùng tool là liệt kê nó trong
"tool_calls" của JSON trả về; hệ thống chạy tool rồi gửi kết quả ở lượt sau (dạng
[tool_result ...]). Mỗi lượt trả về JSON đúng schema:
- "tool_calls": các tool gọi ở lượt này, mỗi phần tử {{"name": ..., "args": {{...}}}}
  với args đúng tham số của tool;
- "text": lời nói kèm theo. Chỉ khi đã xong việc mới để "tool_calls" rỗng và đặt
  TOÀN BỘ câu trả lời cuối cùng, đúng định dạng skill yêu cầu, vào "text".

Các tool:
{tools}"""


class ClaudeCliChatModel(BaseChatModel):
    """Chat model LangChain chạy bằng `claude -p`, dùng được cho create_deep_agent.

        model = ClaudeCliChatModel(model="sonnet")
        create_deep_agent(model=model, backend=..., skills=["/skills/"])

    Mỗi lượt: system prompt của agent + mô tả tool -> `--system-prompt`; hội thoại
    (user, assistant, tool call, kết quả tool) -> prompt; Claude trả
    {"text", "tool_calls"} theo `--json-schema`, thành AIMessage có tool_calls.
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    model: str | None = None
    cli_path: str = "claude"
    timeout_s: int = 600
    extra_args: list[str] = Field(default_factory=list)
    cache_dir: str | None = None
    # đăng nhập riêng của lượt (directLlm claude_cli), xem ClaudeCli.env
    env: dict[str, str] | None = None
    _cli: ClaudeCli = PrivateAttr()

    def model_post_init(self, __context: Any) -> None:
        """Tạo client ClaudeCli (tắt mọi tool có sẵn của Claude Code)."""
        options = CliOptions(
            cli_path=self.cli_path, timeout_s=self.timeout_s, extra_args=self.extra_args
        )
        self._cli = ClaudeCli(
            self.model,
            options=options,
            cache_dir=self.cache_dir,
            env=self.env,
        )

    @property
    def _llm_type(self) -> str:
        """Tên loại model cho LangChain."""
        return "claude-cli"

    @property
    def _identifying_params(self) -> dict[str, Any]:
        """Tham số nhận diện model (cho trace / cache của LangChain)."""
        return {"model": self.model}

    @property
    def total_cost_usd(self) -> float:
        """Tổng chi phí các lời gọi mới (không tính lời gọi lấy từ cache)."""
        return self._cli.total_cost_usd

    def bind_tools(self, tools: Sequence[Any], **kwargs: Any) -> Any:
        """Gắn tool: lưu schema (dạng OpenAI) để đưa vào prompt và --json-schema."""
        kwargs.pop("tool_choice", None)
        kwargs.pop("parallel_tool_calls", None)
        return self.bind(tools=[convert_to_openai_tool(t) for t in tools], **kwargs)

    def with_structured_output(
        self,
        schema: Any,
        *,
        include_raw: bool = False,
        **kwargs: Any,
    ) -> Any:
        """Đầu ra theo schema (lớp pydantic hoặc JSON schema dạng dict) bằng
        `--json-schema` của claude -p; mọi `method` đều đi đường này.

        include_raw=True: trả {"raw": AIMessage, "parsed": ..., "parsing_error": ...}
        như các chat model LangChain khác (lỗi parse không ném ra)."""
        is_model = isinstance(schema, type) and issubclass(schema, BaseModel)
        json_schema = schema.model_json_schema() if is_model else dict(schema)

        def parse(msg: AIMessage) -> Any:
            data = msg.additional_kwargs.get("structured_output")
            parsed, error = None, None
            try:
                if not isinstance(data, dict):
                    raise ValueError("claude CLI không trả structured_output")
                parsed = schema.model_validate(data) if is_model else data
            except ValueError as e:  # gồm pydantic ValidationError
                if not include_raw:
                    raise
                error = e
            if include_raw:
                return {"raw": msg, "parsed": parsed, "parsing_error": error}
            return parsed

        return self.bind(json_schema=json_schema) | RunnableLambda(parse)

    # ---------- dựng prompt ----------
    @staticmethod
    def _text(content: Any) -> str:
        """Nội dung message thành chuỗi (content có thể là list block)."""
        if isinstance(content, str):
            return content
        return "".join(
            b.get("text", "") if isinstance(b, dict) else str(b) for b in content
        )

    @classmethod
    def render(cls, messages: Sequence[BaseMessage]) -> tuple[str, str]:
        """(system prompt, hội thoại dạng văn bản) từ danh sách message."""
        system: list[str] = []
        turns: list[str] = []
        for m in messages:
            text = cls._text(m.content)
            if isinstance(m, SystemMessage):
                system.append(text)
            elif isinstance(m, HumanMessage):
                turns.append(f"[user]\n{text}")
            elif isinstance(m, AIMessage):
                calls = [
                    f'[tool_call id={tc["id"]} name={tc["name"]}] '
                    + json.dumps(tc["args"], ensure_ascii=False)
                    for tc in m.tool_calls
                ]
                turns.append("\n".join(["[assistant]", text, *calls]).strip())
            elif isinstance(m, ToolMessage):
                turns.append(f"[tool_result id={m.tool_call_id} name={m.name}]\n{text}")
        turns.append("[assistant] (lượt tiếp theo của bạn, trả JSON theo schema)")
        return "\n\n".join(system), "\n\n".join(turns)

    @staticmethod
    def reply_schema(tools: Sequence[dict[str, Any]]) -> dict[str, Any]:
        """JSON schema của câu trả lời: text + tool_calls (mỗi tool một nhánh)."""
        props: dict[str, Any] = {"text": {"type": "string"}}
        if tools:
            props["tool_calls"] = {
                "type": "array",
                "items": {
                    "anyOf": [
                        {
                            "type": "object",
                            "properties": {
                                "name": {"const": t["function"]["name"]},
                                "args": t["function"].get(
                                    "parameters", {"type": "object"}
                                ),
                            },
                            "required": ["name", "args"],
                        }
                        for t in tools
                    ]
                },
            }
        return {"type": "object", "properties": props, "required": list(props)}

    @staticmethod
    def describe(tools: Sequence[dict[str, Any]]) -> str:
        """Mô tả tool cho system prompt."""
        return "\n\n".join(
            f"## {t['function']['name']}\n{t['function'].get('description', '')}\n"
            "Tham số: "
            + json.dumps(t["function"].get("parameters", {}), ensure_ascii=False)
            for t in tools
        )

    # ---------- gọi ----------
    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        """Một lượt của agent: gọi claude -p, trả AIMessage (có thể kèm tool_calls)."""
        tools: list[dict[str, Any]] = kwargs.get("tools") or []
        system, prompt = self.render(messages)
        structured = kwargs.get("json_schema")
        if structured:
            return self._generate_structured(system, prompt, structured)
        if tools:
            system += TOOL_PROTOCOL.format(tools=self.describe(tools))
        data, meta = self._cli.call_full(system, prompt, self.reply_schema(tools))
        # tool call tới tool lạ vẫn giữ: deepagent trả lỗi cho model để nó tự sửa
        calls = [
            {
                "name": c["name"],
                "args": c.get("args") or {},
                "id": f"call_{uuid.uuid4().hex[:12]}",
                "type": "tool_call",
            }
            for c in data.get("tool_calls") or []
            if isinstance(c, dict) and isinstance(c.get("name"), str)
        ]
        log.debug(
            "claude_cli.turn",
            "Claude CLI đã trả lời một lượt",
            model=self.model,
            tool_calls=[c["name"] for c in calls],
            cost_usd=meta["cost_usd"],
        )
        msg = AIMessage(
            content=str(data.get("text") or ""),
            tool_calls=calls,
            # usage_metadata: MLflow ghi token lên span / trace (cột Tokens trên GenAI)
            usage_metadata=meta["usage"],
            response_metadata=self._metadata(meta),
        )
        return ChatResult(generations=[ChatGeneration(message=msg)])

    def _stream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> Iterator[ChatGenerationChunk]:
        """claude -p không stream: một lượt như _generate, trả trong một chunk."""
        yield from one_chunk(self._generate(messages, stop, run_manager, **kwargs))

    def _generate_structured(
        self, system: str, prompt: str, schema: dict[str, Any]
    ) -> ChatResult:
        """Một lời gọi trả JSON đúng `schema` (with_structured_output)."""
        data, meta = self._cli.call_full(system, prompt, schema)
        msg = AIMessage(
            content=json.dumps(data, ensure_ascii=False),
            additional_kwargs={"structured_output": data},
            usage_metadata=meta["usage"],
            response_metadata=self._metadata(meta),
        )
        return ChatResult(generations=[ChatGeneration(message=msg)])

    def _metadata(self, meta: CallMeta) -> dict[str, Any]:
        """response_metadata của một lời gọi (id = session_id, đếm vào usage A2A)."""
        return {
            "model_name": self.model or "claude-cli",
            "cost_usd": meta["cost_usd"],
            "cached": meta["cached"],
            "id": meta["request_id"],
        }
