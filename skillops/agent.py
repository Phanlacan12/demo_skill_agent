"""Dựng deepagent từ một thư mục skill."""

import asyncio
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from deepagents import create_deep_agent
from deepagents.backends import LocalShellBackend
from deepagents.backends.protocol import ExecuteResponse

from skillops.config import OFFLINE_MODEL, Settings
from skillops.utils import get_logger, preview

log = get_logger(__name__)

SYSTEM_PROMPT = "Bạn là trợ lý văn thư. Luôn dùng skill phù hợp và trả lời đúng định dạng skill yêu cầu."
SCRIPT_TIMEOUT_S = 30


class SkillScriptBackend(LocalShellBackend):
    """Backend của agent: đọc file trong thư mục skill (ảo, gốc là /skills/) và tool `execute` CHỈ chạy được

        python /skills/<skill>/scripts/<file>.py [tham số...]

    Lệnh được tách bằng shlex và chạy thẳng bằng Python hiện tại (không qua shell), nên không
    có `;`, `|`, `$()`... Mọi lệnh khác bị từ chối. Môi trường của script gần như rỗng (không có
    biến của .env), có timeout. Đường dẫn script là đường dẫn ảo như trong danh sách skill.
    """

    def __init__(self, root_dir: Path, timeout: int = SCRIPT_TIMEOUT_S):
        super().__init__(root_dir=root_dir, virtual_mode=True, timeout=timeout)
        self._skills_root = (Path(root_dir) / "skills").resolve()

    def _resolve_script(self, path: str) -> Path | None:
        script = (self._skills_root.parent / path.lstrip("/")).resolve()
        ok = (
            script.suffix == ".py"
            and script.is_file()
            and script.parent.name == "scripts"
            and script.is_relative_to(self._skills_root)
        )
        return script if ok else None

    def execute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
        try:
            argv = shlex.split(command)
        except ValueError as e:
            log.warning("skill.script.denied", "Lệnh không tách được", reason=str(e), command=preview(command))
            return ExecuteResponse(output=f"Lệnh không hợp lệ: {e}", exit_code=2)
        script = self._resolve_script(argv[1]) if len(argv) >= 2 and argv[0] in ("python", "python3") else None
        if script is None:
            log.warning("skill.script.denied", "Lệnh không phải script của skill, đã từ chối", command=preview(command))
            return ExecuteResponse(
                output="Từ chối: chỉ được chạy `python /skills/<skill>/scripts/<file>.py ...`", exit_code=126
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
            log.error("skill.script.timeout", "Script chạy quá thời gian cho phép", script=rel, timeout_s=timeout)
            return ExecuteResponse(output=f"Hết thời gian chạy script ({timeout}s)", exit_code=124)
        duration_ms = round((time.perf_counter() - t0) * 1000, 1)
        if proc.returncode == 0:
            log.debug("skill.script.run", "Đã chạy script", script=rel, exit_code=0, duration_ms=duration_ms)
        else:
            log.warning(
                "skill.script.failed",
                "Script trả mã lỗi",
                script=rel,
                exit_code=proc.returncode,
                duration_ms=duration_ms,
                stderr=preview(proc.stderr.strip(), 300),
            )
        out = proc.stdout + proc.stderr
        return ExecuteResponse(
            output=out[: self._max_output_bytes], exit_code=proc.returncode, truncated=len(out) > self._max_output_bytes
        )

    async def aexecute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:  # noqa: ASYNC109
        return await asyncio.to_thread(self.execute, command, timeout=timeout)


def make_model(name: str | None = None):
    """Trả về model cho agent. `name` bỏ trống thì lấy SKILL_MODEL trong .env (Settings().skill_model).

    name == OFFLINE_MODEL -> model giả lập; ngược lại trả nguyên tên model LangChain để deepagents tự khởi tạo.
    """
    name = name or Settings().skill_model
    if name == OFFLINE_MODEL:
        from skillops.offline_model import OfflineSkillModel

        return OfflineSkillModel()
    return name


class SkillAgent:
    """Một deepagent dựng từ một thư mục skill (mỗi thư mục skill một instance, không phải singleton).

    agent = SkillAgent("skills/v3/phan-loai-van-ban")
    agent.invoke("Báo cáo sự cố phần mềm")  # {"don_vi": ..., "ly_do": ..., "valid_json": True}
    """

    def __init__(self, skill_dir: str | Path):
        self.skill_dir = Path(skill_dir)
        root = Path(tempfile.mkdtemp(prefix="skillroot_"))
        shutil.copytree(self.skill_dir, root / "skills" / self.skill_dir.name)
        if not (self.skill_dir / "SKILL.md").is_file() or not (self.skill_dir / "scripts").is_dir():
            log.error(
                "agent.build.invalid_skill", "Thư mục skill thiếu SKILL.md hoặc scripts/", skill_dir=str(self.skill_dir)
            )
            raise ValueError(f"{self.skill_dir} không đúng cấu trúc skill: cần SKILL.md và thư mục scripts/")
        self.graph = create_deep_agent(
            model=make_model(),
            system_prompt=SYSTEM_PROMPT,
            backend=SkillScriptBackend(root_dir=root),
            skills=["/skills/"],
        )
        log.debug("agent.build", "Đã dựng agent", skill_dir=str(self.skill_dir), model=Settings().skill_model)

    def invoke(self, text: str) -> dict:
        t0 = time.perf_counter()
        out = self.graph.invoke({"messages": [{"role": "user", "content": text}]})
        content = out["messages"][-1].content
        content = content if isinstance(content, str) else "".join(b.get("text", "") for b in content)
        duration_ms = round((time.perf_counter() - t0) * 1000, 1)
        match = re.search(r"\{.*\}", content, re.S)
        try:
            result = {**json.loads(match.group(0) if match else ""), "valid_json": True}
        except json.JSONDecodeError:
            log.warning(
                "agent.output.invalid_json",
                "Câu trả lời của agent không phải JSON",
                duration_ms=duration_ms,
                output=preview(content, 200),
            )
            return {"don_vi": None, "ly_do": content, "valid_json": False}
        log.debug(
            "agent.invoke",
            "Agent đã trả lời",
            duration_ms=duration_ms,
            steps=len(out["messages"]),
            text=preview(text),
            don_vi=result.get("don_vi"),
        )
        return result
