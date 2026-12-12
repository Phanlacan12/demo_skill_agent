"""Đóng gói một version skill thành một API riêng: tiến trình `skillops serve`.

Tiến trình được tách khỏi lệnh `deploy` (start_new_session) nên vẫn chạy sau khi lệnh
kết thúc; pid và cổng được lưu vào Redis để lần triển khai sau tìm lại và tắt nó.
Log của tiến trình ghi ra <deploy.log_dir>/<deploy_id>.log.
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

from skillops.config import SkillOpsConfig
from skillops.deploy.runtime import DeployRuntime
from skillops.utils import ConfigSingleton, LogManager

log = LogManager().get_logger(__name__)

# API chỉ mở cho gateway trên cùng máy; client đi qua gateway
BACKEND_HOST = "127.0.0.1"


class ProcessLauncher(metaclass=ConfigSingleton):
    """Singleton: bật / tắt tiến trình API cho từng deployment trên máy này."""

    def __init__(self, cfg: SkillOpsConfig) -> None:
        """log_dir lấy từ deploy.log_dir (tương đối theo thư mục chứa config)."""
        self.cfg = cfg
        self.log_dir = cfg.resolve(cfg.deploy.log_dir)
        # tiến trình do chính lệnh này bật (để thu dọn zombie)
        self._children: dict[int, subprocess.Popen] = {}

    def log_file(self, deploy_id: str) -> Path:
        """File log của một deployment."""
        return self.log_dir / f"{deploy_id}.log"

    def free_port(self, used: set[int]) -> int:
        """Cổng trống đầu tiên trong deploy.api_port_range, bỏ qua `used`."""
        lo, hi = self.cfg.deploy.api_port_range
        for port in range(lo, hi + 1):
            if port in used:
                continue
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                try:
                    s.bind((BACKEND_HOST, port))
                except OSError:
                    continue
            return port
        raise RuntimeError(f"Hết cổng trống trong deploy.api_port_range={lo}-{hi}")

    def command(self, port: int) -> list[str]:
        """Lệnh bật API: `python -m skillops --config <file> serve` (cùng config)."""
        if self.cfg.config_file is None:
            raise RuntimeError(
                "deploy cần config nạp từ file YAML (ConfigLoader().load): "
                "tiến trình API mới đọc lại đúng file đó"
            )
        return [
            sys.executable,
            "-m",
            "skillops",
            "--config",
            str(self.cfg.config_file),
            "serve",
            "--host",
            BACKEND_HOST,
            "--port",
            str(port),
        ]

    def start(self, version: int, deploy_id: str, port: int) -> int:
        """Bật tiến trình API ghim `version`; trả về pid."""
        self.log_dir.mkdir(parents=True, exist_ok=True)
        runtime = DeployRuntime(pin_version=version, deployment_id=deploy_id)
        env = {**os.environ, **runtime.as_env()}
        env.pop("FORCE_COLOR", None)  # log ra file: không có mã màu
        log_file = self.log_file(deploy_id)
        with open(log_file, "ab") as out:
            proc = self._spawn(self.command(port), env, out)
        self._children[proc.pid] = proc
        log.info(
            "deploy.launch",
            "Đã bật tiến trình API mới",
            deploy_id=deploy_id,
            version=version,
            port=port,
            pid=proc.pid,
            log_file=self.cfg.relpath(log_file),
        )
        return proc.pid

    def _spawn(
        self, cmd: list[str], env: dict[str, str], out: BinaryIO
    ) -> subprocess.Popen:
        """Bật tiến trình tách nhóm (sống lâu hơn lệnh deploy), log ra `out`."""
        return subprocess.Popen(
            cmd,
            cwd=self.cfg.root,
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
