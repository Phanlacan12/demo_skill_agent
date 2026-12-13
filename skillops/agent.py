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
from dataclasses import dataclass
from pathlib import Path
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


class SkillAgent:
    """Một deepagent dựng từ một thư mục skill (mỗi thư mục skill một instance).

    agent = SkillAgent("skills/v3/phan-loai-van-ban", AgentConfig(model="offline"))
    agent.invoke("Báo cáo sự cố phần mềm").output   # {"don_vi": ..., "ly_do": ...}
    """

    def __init__(self, skill_dir: str | Path, config: AgentConfig | None = None):
        """Kiểm cấu trúc skill, copy sang thư mục tạm rồi dựng deep agent.

        config bỏ trống: AgentConfig mặc định (model giả lập).
        """
        self.skill_dir = Path(skill_dir)
        self.config = config or AgentConfig()
        if (
            not (self.skill_dir / "SKILL.md").is_file()
            or not (self.skill_dir / "scripts").is_dir()
        ):
            log.error(
                "agent.build.invalid_skill",
                "Thư mục skill thiếu SKILL.md hoặc scripts/",
                skill_dir=str(self.skill_dir),
            )
            raise ValueError(
                f"{self.skill_dir} không đúng cấu trúc skill: "
                "cần SKILL.md và thư mục scripts/"
            )
        root = Path(tempfile.mkdtemp(prefix="skillroot_"))
        shutil.copytree(self.skill_dir, root / "skills" / self.skill_dir.name)
        self.graph = create_deep_agent(
            model=ModelFactory().create(self.config.model),
            system_prompt=self.config.system_prompt,
            backend=SkillScriptBackend(
                root_dir=root, timeout=self.config.script_timeout_s
            ),
            skills=["/skills/"],
        )
        log.debug(
            "agent.build",
            "Đã dựng agent",
            skill_dir=str(self.skill_dir),
            model=self.config.model,
        )

    def invoke(self, text: str) -> AgentResult:
        """Gọi agent với một văn bản, trả về câu trả lời và JSON tách được."""
        t0 = time.perf_counter()
        out = self.graph.invoke({"messages": [{"role": "user", "content": text}]})
        content = out["messages"][-1].content
        content = (
            content
            if isinstance(content, str)
            else "".join(b.get("text", "") for b in content)
        )
        duration_ms = round((time.perf_counter() - t0) * 1000, 1)
        output = (
            AgentResult.parse_json(content) if self.config.output == "json" else None
        )
        result = AgentResult(
            content, output, output is not None, duration_ms, len(out["messages"])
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
                duration_ms=duration_ms,
                steps=result.steps,
                text=StructLogger.preview(text),
                output_keys=sorted(output) if output else None,
            )
        return result


class AgentFactory(metaclass=Singleton):
    """Singleton: dựng agent cho một thư mục skill theo AgentConfig.

    agent.runner bỏ trống -> SkillAgent (deepagent + sandbox chạy script).
    agent.runner = "runner.py:Lop" -> nạp Lop từ file runner.py TRONG thư mục skill
    rồi gọi Lop(skill_dir, config, root=root). Lop cần có invoke(text) -> AgentResult.
    Mỗi thư mục skill được nạp thành một module riêng, nên v1 và v2 cùng tên file
    runner không dùng nhầm code của nhau.
    """

    def build(
        self,
        skill_dir: str | Path,
        config: AgentConfig | None = None,
        root: str | Path | None = None,
    ) -> Any:
        """Agent cho skill_dir; root: thư mục config (gốc của đường dẫn options)."""
        config = config or AgentConfig()
        if not config.runner:
            return SkillAgent(skill_dir, config)
        cls = self.load_runner(Path(skill_dir), config.runner)
        log.info(
            "agent.runner.load",
            "Dùng runner của skill thay cho deepagent",
            runner=config.runner,
            skill_dir=str(skill_dir),
        )
        return cls(Path(skill_dir), config, root=Path(root) if root else None)

    @staticmethod
    def load_runner(skill_dir: Path, spec: str) -> Any:
        """Lớp runner từ "file.py:Lop"; file phải nằm trong skill_dir."""
        file_part, sep, attr = spec.partition(":")
        if not sep or not file_part.endswith(".py") or not attr:
            raise ValueError(f"agent.runner {spec!r} phải có dạng 'file.py:Lop'")
        base = skill_dir.resolve()
        path = (base / file_part).resolve()
        if not path.is_relative_to(base) or not path.is_file():
            raise ValueError(f"agent.runner: không thấy {file_part} trong {skill_dir}")
        key = hashlib.sha256(str(path).encode()).hexdigest()[:12]
        module_spec = importlib.util.spec_from_file_location(
            f"skillops_runner_{key}", path
        )
        if module_spec is None or module_spec.loader is None:
            raise ValueError(f"agent.runner: không nạp được {path}")
        module = importlib.util.module_from_spec(module_spec)
        sys.modules[module_spec.name] = module
        # không ghi __pycache__ vào thư mục skill: sẽ lọt vào version khi register
        old_flag, sys.dont_write_bytecode = sys.dont_write_bytecode, True
        try:
            module_spec.loader.exec_module(module)
        finally:
            sys.dont_write_bytecode = old_flag
        try:
            return getattr(module, attr)
        except AttributeError as e:
            raise ValueError(f"agent.runner: {file_part} không có {attr!r}") from e
