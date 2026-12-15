"""Đóng gói một version skill thành một API riêng: tiến trình `skillops serve`.

Tiến trình chạy bằng file project (`skillops --project P serve --skill <tên>`), ghim
version cần phục vụ: không cần gì của người viết skill. Nó được
tách khỏi lệnh `deploy` (start_new_session) nên vẫn chạy sau khi lệnh kết thúc; pid
và cổng được lưu vào Redis của project để lần triển khai sau tìm lại và tắt nó.
Log của tiến trình ghi ra <log.dir của project>/<deploy_id>.log.
"""

from __future__ import annotations

import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import BinaryIO

from skillops.deploy.project import ProjectConfig
from skillops.deploy.runtime import DeployRuntime
from skillops.utils import ConfigSingleton, LogManager

log = LogManager().get_logger(__name__)

# API chỉ mở cho gateway trên cùng máy; client đi qua gateway
BACKEND_HOST = "127.0.0.1"


class ProcessLauncher(metaclass=ConfigSingleton):
    """Singleton: bật / tắt tiến trình API của project trên máy này."""

    def __init__(self, cfg: ProjectConfig) -> None:
        """log.dir của project (tương đối theo thư mục chứa file project)."""
        self.cfg = cfg
        self.log_dir = cfg.log_path
        # tiến trình do chính lệnh này bật (để thu dọn zombie)
        self._children: dict[int, subprocess.Popen] = {}

    def log_file(self, deploy_id: str) -> Path:
        """File log của một deployment."""
        return self.log_dir / f"{deploy_id}.log"

    def free_port(self, used: set[int]) -> int:
        """Cổng trống đầu tiên trong api_port_range, bỏ qua `used`."""
        lo, hi = self.cfg.api_port_range
        for port in range(lo, hi + 1):
            if port in used:
                continue
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                try:
                    s.bind((BACKEND_HOST, port))
                except OSError:
                    continue
            return port
        raise RuntimeError(f"Hết cổng trống trong api_port_range={lo}-{hi}")

    def command(self, name: str, port: int) -> list[str]:
        """Lệnh bật API: `python -m skillops --project <file> serve --skill <tên>`."""
        if self.cfg.config_file is None:
            raise RuntimeError(
                "deploy cần config của project nạp từ file YAML (ProjectLoader().load):"
                " tiến trình API mới đọc lại đúng file đó"
            )
        return [
            sys.executable,
            "-m",
            "skillops",
            "--project",
            str(self.cfg.config_file),
            "serve",
            "--skill",
            name,
            "--host",
            BACKEND_HOST,
            "--port",
            str(port),
        ]

    def start(
        self,
        name: str,
        version: int,
        deploy_id: str,
        port: int,
        prefix: str,
    ) -> int:
        """Bật tiến trình API của skill `name` ghim `version`; trả về pid.

        prefix: tiền tố key Redis của skill trong project (heartbeat gửi vào đó).
        """
        self.log_dir.mkdir(parents=True, exist_ok=True)
        runtime = DeployRuntime(
            pin_version=version,
            deployment_id=deploy_id,
            state_url=self.cfg.redis_url,
            state_prefix=prefix,
        )
        env = {**os.environ, **runtime.as_env()}
        env.pop("FORCE_COLOR", None)  # log ra file: không có mã màu
        log_file = self.log_file(deploy_id)
        with open(log_file, "ab") as out:
            proc = self._spawn(self.command(name, port), env, out, self.cfg.root)
        self._children[proc.pid] = proc
        log.info(
            "deploy.launch",
            "Đã bật tiến trình API mới",
            skill=name,
            deploy_id=deploy_id,
            version=version,
            port=port,
            pid=proc.pid,
            log_file=self.cfg.relpath(log_file),
        )
        return proc.pid

    @staticmethod
    def _spawn(
        cmd: list[str], env: dict[str, str], out: BinaryIO, cwd: Path
    ) -> subprocess.Popen:
        """Bật tiến trình tách nhóm (sống lâu hơn lệnh deploy), log ra `out`."""
        return subprocess.Popen(
            cmd,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )

    def is_running(self, pid: int | None) -> bool:
        """Tiến trình còn chạy không."""
        if not pid:
            return False
        if pid in self._children:
            return self._children[pid].poll() is None
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True

    @staticmethod
    def is_our_api(pid: int, port: int) -> bool:
        """Chống tắt nhầm khi pid đã bị hệ điều hành cấp lại cho tiến trình khác."""
        try:
            cmd = subprocess.run(
                ["ps", "-o", "command=", "-p", str(pid)],
                capture_output=True,
                text=True,
                check=False,
                timeout=5,
            ).stdout
        except (OSError, subprocess.TimeoutExpired):
            return False
        return "skillops" in cmd and " serve " in cmd and f"--port {port}" in cmd

    def stop(self, pid: int | None, port: int, grace_s: float = 10) -> bool:
        """SIGTERM cả nhóm tiến trình (uvicorn tắt êm), quá grace_s thì SIGKILL.

        Trả True nếu tiến trình đã tắt.
        """
        if pid is None or not self.is_running(pid):
            return True
        if pid not in self._children and not self.is_our_api(pid, port):
            log.warning(
                "deploy.stop.skipped",
                "pid không còn là tiến trình API của deployment, không tắt",
                pid=pid,
            )
            return False
        self._signal(pid, signal.SIGTERM)
        deadline = time.monotonic() + grace_s
        while self.is_running(pid) and time.monotonic() < deadline:
            time.sleep(0.2)
        if self.is_running(pid):
            log.warning(
                "deploy.stop.kill",
                "Tiến trình không tự tắt, SIGKILL",
                pid=pid,
                grace_s=grace_s,
            )
            self._signal(pid, signal.SIGKILL)
            if pid in self._children:
                self._children[pid].wait(timeout=5)
        self._children.pop(pid, None)
        return not self.is_running(pid)

    @staticmethod
    def _signal(pid: int, sig: int) -> None:
        """Gửi tín hiệu cho cả nhóm tiến trình (gồm script con), không được thì pid."""
        try:
            # start_new_session: pid cũng là id nhóm
            os.killpg(pid, sig)
        except (ProcessLookupError, PermissionError):
            try:
                os.kill(pid, sig)
            except ProcessLookupError:
                pass
