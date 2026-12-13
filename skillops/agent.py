"""Dựng deepagent từ một thư mục skill."""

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
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any

from deepagents import create_deep_agent
from deepagents.backends import LocalShellBackend
from deepagents.backends.protocol import ExecuteResponse

from skillops.config import OFFLINE_MODEL, AgentConfig
from skillops.utils import LogManager, Singleton, StructLogger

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
            proc = subprocess.run(
                [sys.executable, "-B", "-E", "-s", str(script), *argv[2:]],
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
    """Singleton: tạo model cho agent từ tên trong AgentConfig.model."""

    def create(self, name: str = OFFLINE_MODEL) -> Any:
        """Model giả lập khi name là OFFLINE_MODEL.

        Tên khác được trả nguyên (tên model LangChain) để deepagents khởi tạo.
        """
        if name == OFFLINE_MODEL:
            from skillops.offline_model import OfflineSkillModel

            return OfflineSkillModel()
        return name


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

    Agent có sẵn: SkillAgent (deepagent + sandbox). Agent riêng khai báo trong YAML:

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
    """Agent mặc định: deepagent dựng từ một thư mục skill (mỗi thư mục một instance).

    agent = SkillAgent("skills/v3/phan-loai-van-ban", AgentConfig(model="offline"))
    agent.invoke("Báo cáo sự cố phần mềm").output   # {"don_vi": ..., "ly_do": ...}
    """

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
        tmp = Path(tempfile.mkdtemp(prefix="skillroot_"))
        shutil.copytree(self.skill_dir, tmp / "skills" / self.skill_dir.name)
        self.graph = create_deep_agent(
            model=ModelFactory().create(self.config.model),
            system_prompt=self.config.system_prompt,
            backend=SkillScriptBackend(
                root_dir=tmp, timeout=self.config.script_timeout_s
            ),
            skills=["/skills/"],
        )
        log.debug(
            "agent.build",
            "Đã dựng agent",
            skill_dir=str(self.skill_dir),
            model=self.config.model,
        )

    def predict(self, text: str) -> Prediction:
        """Chạy deepagent, trả câu trả lời cuối cùng và số message."""
        out = self.graph.invoke({"messages": [{"role": "user", "content": text}]})
        content = out["messages"][-1].content
        content = (
            content
            if isinstance(content, str)
            else "".join(b.get("text", "") for b in content)
        )
        return Prediction(content, len(out["messages"]))


class AgentFactory(metaclass=Singleton):
    """Singleton: dựng agent cho một thư mục skill theo AgentConfig.

    agent.class bỏ trống -> SkillAgent (deepagent + sandbox chạy script).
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
