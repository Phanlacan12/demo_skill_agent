"""Dựng deepagent từ một thư mục skill."""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from abc import ABC, abstractmethod
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Any

import yaml
from deepagents import create_deep_agent
from deepagents.backends import LocalShellBackend
from deepagents.backends.protocol import ExecuteResponse
from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import ToolMessage

from skillops.config import API_MODEL, CLAUDE_CLI_MODEL, OFFLINE_MODEL, AgentConfig
from skillops.utils import LogManager, Singleton, StructLogger

if TYPE_CHECKING:
    from skillops.a2a.runtime import ReviewResult, RunContext

log = LogManager().get_logger(__name__)

SCRIPT_TIMEOUT_S = AgentConfig.script_timeout_s


class SkillScriptBackend(LocalShellBackend):
    """Backend của agent: đọc file trong skill, tool `execute` chỉ chạy script.

    Thư mục skill là thư mục ảo, gốc /skills/. Tool `execute` CHỈ chạy được

        python /skills/<skill>/scripts/<file>.py [tham số...]

    Lệnh được tách bằng shlex và chạy thẳng bằng Python hiện tại (không qua shell),
    nên không có `;`, `|`, `$()`... Mọi lệnh khác bị từ chối. Môi trường của script gần
    như rỗng (không có biến của .env), có timeout. Đường dẫn script là đường dẫn ảo
    như trong danh sách skill.
    """

    def __init__(self, root_dir: Path, timeout: int = SCRIPT_TIMEOUT_S):
        """root_dir: thư mục tạm chứa skills/; timeout: giây cho mỗi script."""
        super().__init__(root_dir=root_dir, virtual_mode=True, timeout=timeout)
        self._skills_root = (Path(root_dir) / "skills").resolve()

    def _resolve_script(self, path: str) -> Path | None:
        """Đường dẫn thật của script nếu là file .py trong scripts/ của skill."""
        script = (self._skills_root.parent / path.lstrip("/")).resolve()
        ok = (
            script.suffix == ".py"
            and script.is_file()
            and script.parent.name == "scripts"
            and script.is_relative_to(self._skills_root)
        )
        return script if ok else None

    def execute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
        """Chạy script của skill; lệnh không đúng mẫu bị từ chối."""
        try:
            argv = shlex.split(command)
        except ValueError as e:
            log.warning(
                "skill.script.denied",
                "Lệnh không tách được",
                reason=str(e),
                command=StructLogger.preview(command),
            )
            return ExecuteResponse(output=f"Lệnh không hợp lệ: {e}", exit_code=2)
        script = (
            self._resolve_script(argv[1])
            if len(argv) >= 2 and argv[0] in ("python", "python3")
            else None
        )
        if script is None:
            log.warning(
                "skill.script.denied",
                "Lệnh không phải script của skill, đã từ chối",
                command=StructLogger.preview(command),
            )
            return ExecuteResponse(
                output=(
                    "Từ chối: chỉ được chạy "
                    "`python /skills/<skill>/scripts/<file>.py ...`"
                ),
                exit_code=126,
            )
        rel = script.relative_to(self._skills_root).as_posix()
        timeout = timeout or self._default_timeout
        t0 = time.perf_counter()
        try:
            # -X utf8: stdout UTF-8 cả trên Windows (-E bỏ qua PYTHONIOENCODING, console
            # mặc định cp1252 không in được tiếng Việt)
            proc = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-E",
                    "-s",
                    "-X",
                    "utf8",
                    str(script),
                    *argv[2:],
                ],
                cwd=script.parent.parent,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
                env={"PATH": os.defpath, "PYTHONIOENCODING": "utf-8"},
            )
        except subprocess.TimeoutExpired:
            log.error(
                "skill.script.timeout",
                "Script chạy quá thời gian cho phép",
                script=rel,
                timeout_s=timeout,
            )
            return ExecuteResponse(
                output=f"Hết thời gian chạy script ({timeout}s)", exit_code=124
            )
        duration_ms = round((time.perf_counter() - t0) * 1000, 1)
        if proc.returncode == 0:
            log.debug(
                "skill.script.run",
                "Đã chạy script",
                script=rel,
                exit_code=0,
                duration_ms=duration_ms,
            )
        else:
            log.warning(
                "skill.script.failed",
                "Script trả mã lỗi",
                script=rel,
                exit_code=proc.returncode,
                duration_ms=duration_ms,
                stderr=StructLogger.preview(proc.stderr.strip(), 300),
            )
        out = proc.stdout + proc.stderr
        return ExecuteResponse(
            output=out[: self._max_output_bytes],
            exit_code=proc.returncode,
            truncated=len(out) > self._max_output_bytes,
        )

    async def aexecute(
        self, command: str, *, timeout: int | None = None
    ) -> ExecuteResponse:
        """Bản async của execute, chạy trong thread riêng."""
        return await asyncio.to_thread(self.execute, command, timeout=timeout)


class ModelFactory(metaclass=Singleton):
    """Singleton: tạo model của nhánh API từ tên trong AgentConfig.model."""

    def create(self, name: str = OFFLINE_MODEL) -> Any:
        """Model giả lập khi name là OFFLINE_MODEL.

        Tên khác được trả nguyên (tên model LangChain) để deepagents khởi tạo.
        """
        if name == OFFLINE_MODEL:
            from skillops.offline_model import OfflineSkillModel

            return OfflineSkillModel()
        return name


# Tên tool của Claude Code (allowed-tools viết cho Claude Code) -> tool của deepagent
CLAUDE_CODE_TOOLS = {
    "read": "read_file",
    "write": "write_file",
    "edit": "edit_file",
    "multiedit": "edit_file",
    "glob": "glob",
    "grep": "grep",
    "ls": "ls",
    "bash": "execute",
    "task": "task",
    "agent": "task",
}
DEEPAGENT_TOOLS = (
    "ls",
    "read_file",
    "write_file",
    "edit_file",
    "delete",
    "glob",
    "grep",
    "execute",
    "task",
)


@dataclass(frozen=True)
class SkillSpec:
    """Phần frontmatter của SKILL.md mà agent dùng.

    model: model skill chỉ định (`model:`), dùng khi agent.model chỉ chọn nhánh
           ("claude-cli" hoặc "api"); None: không chỉ định.
    tools: tool của deepagent được dùng, từ `allowed-tools` (chuỗi cách nhau bằng
           khoảng trắng/dấu phẩy, hoặc list). Nhận cả tên của deepagent (read_file,
           execute...) lẫn của Claude Code (Read, Bash(python:*)...); read_file luôn
           có (để đọc SKILL.md). None: không khai báo, dùng mọi tool.
    """

    name: str
    model: str | None = None
    tools: tuple[str, ...] | None = None

    @classmethod
    def load(cls, skill_dir: Path) -> "SkillSpec":
        """Đọc frontmatter (khối --- ... --- đầu file) của skill_dir/SKILL.md."""
        text = (Path(skill_dir) / "SKILL.md").read_text(encoding="utf-8")
        match = re.match(r"\A---\s*\n(.*?)\n---\s*(\n|\Z)", text, re.S)
        meta = (yaml.safe_load(match.group(1)) if match else None) or {}
        if not isinstance(meta, dict):
            raise ValueError(f"Frontmatter của {skill_dir}/SKILL.md không phải mapping")
        raw = meta.get("allowed-tools")
        return cls(
            name=str(meta.get("name") or Path(skill_dir).name),
            model=str(meta["model"]) if meta.get("model") else None,
            tools=cls.tool_names(raw) if raw else None,
        )

    @staticmethod
    def tool_names(raw: str | list[str]) -> tuple[str, ...]:
        """allowed-tools -> tên tool của deepagent (bỏ qua tool không có)."""
        items = (
            raw if isinstance(raw, list) else re.findall(r"[\w-]+(?:\([^)]*\))?", raw)
        )
        names = ["read_file"]
        for item in items:
            base = str(item).split("(", 1)[0].strip()
            name = (
                base if base in DEEPAGENT_TOOLS else CLAUDE_CODE_TOOLS.get(base.lower())
            )
            if name is None:
                log.warning(
                    "skill.tools.unknown",
                    "allowed-tools có tool deepagent không có, bỏ qua",
                    tool=str(item),
                )
            elif name not in names:
                names.append(name)
        return tuple(names)


class AllowedToolsMiddleware(AgentMiddleware):
    """Chỉ cho model thấy và gọi các tool trong `allowed` (allowed-tools của skill).

    Lọc danh sách tool gửi cho model; tool call tới tool khác bị trả lỗi thay vì chạy.
    """

    def __init__(self, allowed: Sequence[str]):
        """allowed: tên tool của deepagent."""
        super().__init__()
        self.allowed = frozenset(allowed)

    def _filter(self, request: Any) -> Any:
        """Request chỉ còn tool được phép."""
        tools = [t for t in request.tools if self._name(t) in self.allowed]
        return request.override(tools=tools)

    @staticmethod
    def _name(tool: Any) -> str | None:
        """Tên của tool (BaseTool hoặc dict)."""
        return (
            tool.get("name") if isinstance(tool, dict) else getattr(tool, "name", None)
        )

    def _reject(self, request: Any) -> ToolMessage | None:
        """ToolMessage lỗi nếu tool call tới tool không được phép."""
        name = request.tool_call["name"]
        if name in self.allowed:
            return None
        log.warning(
            "skill.tools.denied", "Tool không nằm trong allowed-tools", tool=name
        )
        return ToolMessage(
            content=f"Error: tool {name} không được skill cho phép (allowed-tools).",
            tool_call_id=request.tool_call["id"] or "",
            name=name,
            status="error",
        )

    def wrap_model_call(self, request: Any, handler: Callable) -> Any:
        """Lọc tool trước khi tới model."""
        return handler(self._filter(request))

    async def awrap_model_call(self, request: Any, handler: Callable) -> Any:
        """Bản async của wrap_model_call."""
        return await handler(self._filter(request))

    def wrap_tool_call(self, request: Any, handler: Callable) -> Any:
        """Từ chối tool call tới tool không được phép."""
        return self._reject(request) or handler(request)

    async def awrap_tool_call(self, request: Any, handler: Callable) -> Any:
        """Bản async của wrap_tool_call."""
        return self._reject(request) or await handler(request)


@dataclass(frozen=True)
class AgentResult:
    """Kết quả một lần gọi agent.

    text:       câu trả lời cuối cùng (nguyên văn);
    output:     JSON tách được từ câu trả lời (agent.output=json); None nếu không
                có JSON hoặc agent.output=text;
    valid_json: tách được JSON object hay không.
    """

    text: str
    output: dict[str, Any] | None
    valid_json: bool
    latency_ms: float
    steps: int

    @property
    def value(self) -> Any:
        """Giá trị để chấm: output JSON nếu có, ngược lại câu trả lời nguyên văn."""
        return self.output if self.output is not None else self.text

    @staticmethod
    def parse_json(content: str) -> dict[str, Any] | None:
        """JSON object từ dấu { đầu tiên tới } cuối cùng trong câu trả lời.

        LLM hay bọc JSON trong chữ hoặc trong khối ```json.
        """
        match = re.search(r"\{.*\}", content, re.S)
        if match is None:
            return None
        try:
            data = json.loads(match.group(0))
        except json.JSONDecodeError:
            return None
        return data if isinstance(data, dict) else None


def load_file_module(path: Path, prefix: str = "skillops_file") -> ModuleType:
    """Nạp một file .py thành module riêng (theo đường dẫn, không đụng sys.path).

    Tên module gồm hash của đường dẫn, nên cùng tên file ở hai version skill là hai
    module khác nhau. Không ghi __pycache__ vào thư mục skill (sẽ lọt vào version
    khi register).
    """
    path = Path(path).resolve()
    key = hashlib.sha256(str(path).encode()).hexdigest()[:12]
    spec = importlib.util.spec_from_file_location(f"{prefix}_{path.stem}_{key}", path)
    if spec is None or spec.loader is None:
        raise ValueError(f"Không nạp được {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    old_flag, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = old_flag
    return module


@dataclass(frozen=True)
class Prediction:
    """Kết quả của `BaseAgent.predict` khi cần báo thêm số bước (mặc định 1)."""

    value: Any
    steps: int = 1


class BaseAgent(ABC):
    """Lớp gốc của MỌI agent trong skillops. Agent riêng của dev kế thừa lớp này.

    skillops (eval, serve) chỉ gọi `invoke(text) -> AgentResult`. Lớp con chỉ cần
    hiện thực một hàm:

        predict(text) -> dict | str | Prediction
            dict: output JSON; str: câu trả lời (tách JSON nếu agent.output=json);
            Prediction(value, steps): như trên, kèm số bước.

    `invoke` là phần base (FINAL, không ghi đè): đo thời gian, dựng AgentResult,
    ghi log như nhau cho mọi agent. Lớp con dùng sẵn: `skill_dir` (version đang
    chạy), `config` (AgentConfig), `root` (thư mục config), `options`,
    `option_path(key)`, `load_script("file.py")` (nạp script CỦA VERSION NÀY).

    Agent có sẵn: SkillAgent (deepagent + sandbox; nhánh ApiSkillAgent /
    ClaudeCliSkillAgent). Agent riêng khai báo trong YAML:

        agent:
          class: scripts/my_agent.py:MyAgent   # file nằm trong thư mục skill
          options: {...}
    """

    FINAL = ("invoke",)

    def __init_subclass__(cls, **kwargs: Any) -> None:
        """Chặn lớp con ghi đè phần base (FINAL): chỉ hiện thực predict."""
        super().__init_subclass__(**kwargs)
        if overridden := [n for n in BaseAgent.FINAL if n in cls.__dict__]:
            raise TypeError(
                f"{cls.__name__} không được ghi đè phần base của BaseAgent: "
                f"{overridden}; hiện thực predict()"
            )

    def __init__(
        self,
        skill_dir: str | Path,
        config: AgentConfig | None = None,
        root: str | Path | None = None,
    ):
        """skill_dir: thư mục skill (có SKILL.md); root: gốc của đường dẫn options."""
        self.skill_dir = Path(skill_dir)
        self.config = config or AgentConfig()
        self.root = Path(root) if root else Path.cwd()
        if not (self.skill_dir / "SKILL.md").is_file():
            raise ValueError(
                f"{self.skill_dir} không đúng cấu trúc skill: thiếu SKILL.md"
            )

    # ---------- tiện ích cho lớp con ----------
    @property
    def options(self) -> dict[str, Any]:
        """agent.options trong config (bản sao)."""
        return dict(self.config.options or {})

    def option_path(self, key: str) -> Path:
        """options[key] thành đường dẫn tuyệt đối (tương đối: theo thư mục config)."""
        raw = self.options.get(key)
        if not raw:
            raise ValueError(f"agent.options.{key} chưa khai báo")
        p = Path(str(raw)).expanduser()
        return p if p.is_absolute() else (self.root / p).resolve()

    def load_script(self, name: str) -> ModuleType:
        """Nạp scripts/<name> của CHÍNH version này (v1, v2 không lẫn code)."""
        return load_file_module(self.skill_dir / "scripts" / name, "skillops_script")

    # ---------- lớp con hiện thực ----------
    @abstractmethod
    def predict(self, text: str) -> dict[str, Any] | str | Prediction:
        """Trả lời một input: dict (JSON), str (câu trả lời) hoặc Prediction."""

    def review(self, ctx: RunContext) -> ReviewResult:
        """Chấm một lượt A2A (docs/chuan-hoa-a2a.md, H4); TaskExecutor lo phần còn lại.

        Mặc định (cầu nối cho agent chỉ có predict): gửi mô tả lượt
        (`task_prompt`) cho predict, lấy `items` / `findings` trong JSON trả về.
        """
        from skillops.a2a.runtime import ReviewResult, task_prompt

        pred = self.predict(task_prompt(ctx, ctx.work))
        value = pred.value if isinstance(pred, Prediction) else pred
        return ReviewResult.parse(value)

    # ---------- base (FINAL) ----------
    def invoke(self, text: str) -> AgentResult:
        """Gọi predict, đo thời gian, dựng AgentResult và ghi log."""
        t0 = time.perf_counter()
        pred = self.predict(text)
        if not isinstance(pred, Prediction):
            pred = Prediction(pred)
        duration_ms = round((time.perf_counter() - t0) * 1000, 1)
        output: dict[str, Any] | None
        if isinstance(pred.value, dict):
            content, output = json.dumps(pred.value, ensure_ascii=False), pred.value
        else:
            content = str(pred.value)
            output = (
                AgentResult.parse_json(content)
                if self.config.output == "json"
                else None
            )
        result = AgentResult(
            content, output, output is not None, duration_ms, pred.steps
        )
        if self.config.output == "json" and output is None:
            log.warning(
                "agent.output.invalid_json",
                "Câu trả lời của agent không phải JSON",
                duration_ms=duration_ms,
                output=StructLogger.preview(content, 200),
            )
        else:
            log.debug(
                "agent.invoke",
                "Agent đã trả lời",
                agent=type(self).__name__,
                duration_ms=duration_ms,
                steps=result.steps,
                text=StructLogger.preview(text),
                output_keys=sorted(output) if output else None,
            )
        return result


class SkillAgent(BaseAgent):
    """Lớp gốc của deepagent dựng từ một thư mục skill (mỗi thư mục một instance).

    Phần chung của hai nhánh: kiểm cấu trúc skill, copy sang thư mục tạm, sandbox
    `SkillScriptBackend`, đọc frontmatter SKILL.md (`SkillSpec`), giới hạn tool theo
    `allowed-tools`, dựng `create_deep_agent`, chạy và lấy câu trả lời cuối. Nhánh
    con chỉ hiện thực `create_model()`:

        ApiSkillAgent        model LangChain gọi API của provider (cần API key),
                             hoặc model giả lập "offline";
        ClaudeCliSkillAgent  ClaudeCliChatModel gọi `claude -p` (Claude Code đã đăng
                             nhập, không cần API key).

    Gọi thẳng SkillAgent(...) sẽ chọn nhánh theo config.model ("claude-cli[:model]"
    -> ClaudeCliSkillAgent, còn lại -> ApiSkillAgent):

        agent = SkillAgent("skills/v3/phan-loai-van-ban", AgentConfig(model="offline"))
        agent.invoke("Báo cáo sự cố phần mềm").output   # {"don_vi": ..., "ly_do": ...}
    """

    BRANCH = ""  # tên nhánh, ghi vào log

    def __new__(cls, *args: Any, **kwargs: Any) -> "SkillAgent":
        """SkillAgent(...) -> instance của nhánh hợp với config.model."""
        branch = cls
        if cls is SkillAgent:
            config = kwargs.get("config", args[1] if len(args) > 1 else None)
            branch = SkillAgent.branch_for((config or AgentConfig()).model)
        return super().__new__(branch)

    @staticmethod
    def branch_for(model: str) -> type["SkillAgent"]:
        """Lớp nhánh cho giá trị agent.model."""
        if model == CLAUDE_CLI_MODEL or model.startswith(f"{CLAUDE_CLI_MODEL}:"):
            return ClaudeCliSkillAgent
        return ApiSkillAgent

    def __init__(
        self,
        skill_dir: str | Path,
        config: AgentConfig | None = None,
        root: str | Path | None = None,
    ):
        """Kiểm cấu trúc skill, copy sang thư mục tạm rồi dựng deep agent.

        config bỏ trống: AgentConfig mặc định (model giả lập).
        """
        skill_dir = Path(skill_dir)
        if (
            not (skill_dir / "SKILL.md").is_file()
            or not (skill_dir / "scripts").is_dir()
        ):
            log.error(
                "agent.build.invalid_skill",
                "Thư mục skill thiếu SKILL.md hoặc scripts/",
                skill_dir=str(skill_dir),
            )
            raise ValueError(
                f"{skill_dir} không đúng cấu trúc skill: "
                "cần SKILL.md và thư mục scripts/"
            )
        super().__init__(skill_dir, config, root)
        self.spec = SkillSpec.load(self.skill_dir)
        tmp = Path(tempfile.mkdtemp(prefix="skillroot_"))
        self.model = self.create_model()
        self.graph = self.build_graph(tmp, self.model)
        log.debug(
            "agent.build",
            "Đã dựng agent",
            skill_dir=str(self.skill_dir),
            branch=self.BRANCH,
            model=self.model_name,
            tools=list(self.spec.tools) if self.spec.tools else "all",
        )

    @property
    def model_name(self) -> str | None:
        """Tên model thực dùng: phần sau "<nhánh>:" của agent.model, hoặc `model`
        trong SKILL.md khi agent.model chỉ chọn nhánh."""
        prefix, sep, name = self.config.model.partition(":")
        if prefix in (CLAUDE_CLI_MODEL, API_MODEL):
            return (name if sep else None) or self.spec.model
        return self.config.model

    def create_model(self) -> Any:
        """Chat model (hoặc tên model LangChain) cho create_deep_agent.

        Nhánh con hiện thực; không đánh dấu abstract vì SkillAgent(...) vẫn gọi được
        (`__new__` trả instance của nhánh).
        """
        raise NotImplementedError(f"{type(self).__name__} phải hiện thực create_model")

    def build_graph(self, root: Path, model: Any) -> Any:
        """Deepagent trên sandbox gốc `root` (skill chép vào root/skills/)."""
        target = root / "skills" / self.skill_dir.name
        if not target.exists():
            shutil.copytree(self.skill_dir, target)
        return create_deep_agent(
            model=model,
            system_prompt=self.config.system_prompt,
            backend=SkillScriptBackend(
                root_dir=root, timeout=self.config.script_timeout_s
            ),
            skills=["/skills/"],
            middleware=(
                [AllowedToolsMiddleware(self.spec.tools)] if self.spec.tools else []
            ),
        )

    @staticmethod
    def run_graph(graph: Any, text: str) -> Prediction:
        """Chạy deepagent một lượt, trả câu trả lời cuối cùng và số message."""
        out = graph.invoke({"messages": [{"role": "user", "content": text}]})
        content = out["messages"][-1].content
        content = (
            content
            if isinstance(content, str)
            else "".join(b.get("text", "") for b in content)
        )
        return Prediction(content, len(out["messages"]))

    def predict(self, text: str) -> Prediction:
        """Chạy deepagent, trả câu trả lời cuối cùng và số message."""
        return self.run_graph(self.graph, text)

    def review(self, ctx: RunContext) -> ReviewResult:
        """Một lượt A2A: deepagent riêng của lượt, sandbox gốc = thư mục tạm của lượt
        (/skills, /inputs, /repos), model = LLM của lượt (directLlm)."""
        from skillops.a2a.runtime import ReviewResult, task_prompt

        prompt = task_prompt(ctx, Path("/"))  # đường dẫn ảo của sandbox
        graph = self.build_graph(ctx.work, ctx.llm)
        pred = self.run_graph(graph, prompt)
        return ReviewResult.parse(AgentResult.parse_json(str(pred.value)))


class ApiSkillAgent(SkillAgent):
    """Nhánh API: deepagent như thường, model LangChain gọi API (cần API key).

    agent.model: "<provider>:<model>" (vd "anthropic:claude-sonnet-4-5"), "api" (lấy
    `model` trong SKILL.md, phải là tên LangChain) hoặc "offline" (model giả lập).
    """

    BRANCH = "api"

    def create_model(self) -> Any:
        """Model giả lập hoặc tên model LangChain (deepagents tự khởi tạo)."""
        name = self.model_name
        if not name:
            raise ValueError(
                "agent.model=api nhưng SKILL.md không khai báo `model` "
                f"({self.skill_dir}); ghi rõ agent.model: <provider>:<model>"
            )
        return ModelFactory().create(name)


class ClaudeCliSkillAgent(SkillAgent):
    """Nhánh Claude CLI: deepagent, mỗi lượt của model là một lời gọi `claude -p`.

    agent.model: "claude-cli:<model>" (sonnet, opus, haiku hoặc tên đầy đủ) hoặc
    "claude-cli" (lấy `model` trong SKILL.md; không có thì model mặc định của tài
    khoản). Tool vẫn do deepagent chạy (sandbox, allowed-tools của skill); tool có
    sẵn của Claude Code bị tắt. agent.options dùng: cli_path (mặc định "claude"),
    cli_timeout_s (600), cli_args (tham số thêm), cache_dir (cache lời gọi, tương
    đối theo thư mục config).
    """

    BRANCH = "claude-cli"

    def create_model(self) -> Any:
        """ClaudeCliChatModel theo model đã chọn và agent.options."""
        from skillops.claude_cli import ClaudeCliChatModel

        opts = self.options
        return ClaudeCliChatModel(
            model=self.model_name,
            cli_path=str(opts.get("cli_path", "claude")),
            timeout_s=int(opts.get("cli_timeout_s", 600)),
            extra_args=[str(a) for a in opts.get("cli_args", [])],
            cache_dir=(
                str(self.option_path("cache_dir")) if opts.get("cache_dir") else None
            ),
        )


class AgentFactory(metaclass=Singleton):
    """Singleton: dựng agent cho một thư mục skill theo AgentConfig.

    agent.class bỏ trống -> SkillAgent (deepagent + sandbox chạy script), nhánh
    ApiSkillAgent hoặc ClaudeCliSkillAgent theo agent.model.
    agent.class = "scripts/file.py:Lop" -> nạp Lop từ file TRONG thư mục skill (được
    đánh version, kiểm digest cùng skill). Lop phải kế thừa skillops.BaseAgent; được
    gọi Lop(skill_dir, config, root=root). Mỗi thư mục skill nạp thành module riêng,
    nên v1 và v2 cùng tên file không dùng nhầm code của nhau.
    """

    def build(
        self,
        skill_dir: str | Path,
        config: AgentConfig | None = None,
        root: str | Path | None = None,
    ) -> BaseAgent:
        """Agent cho skill_dir; root: thư mục config (gốc của đường dẫn options)."""
        config = config or AgentConfig()
        if not config.cls:
            return SkillAgent(skill_dir, config, root)
        cls = self.load_class(Path(skill_dir), config.cls)
        log.info(
            "agent.class.load",
            "Dùng agent riêng của skill thay cho deepagent",
            agent_class=config.cls,
            skill_dir=str(skill_dir),
        )
        return cls(Path(skill_dir), config, root=root)

    @staticmethod
    def load_class(skill_dir: Path, spec: str) -> type[BaseAgent]:
        """Lớp agent từ "file.py:Lop"; file trong skill_dir, Lop kế thừa BaseAgent."""
        file_part, sep, attr = spec.partition(":")
        if not sep or not file_part.endswith(".py") or not attr:
            raise ValueError(f"agent.class {spec!r} phải có dạng 'file.py:Lop'")
        base = skill_dir.resolve()
        path = (base / file_part).resolve()
        if not path.is_relative_to(base) or not path.is_file():
            raise ValueError(f"agent.class: không thấy {file_part} trong {skill_dir}")
        module = load_file_module(path, "skillops_agent")
        cls = getattr(module, attr, None)
        if cls is None:
            raise ValueError(f"agent.class: {file_part} không có {attr!r}")
        if not (isinstance(cls, type) and issubclass(cls, BaseAgent)):
            raise ValueError(
                f"agent.class={spec!r} phải là lớp kế thừa skillops.BaseAgent"
            )
        return cls
