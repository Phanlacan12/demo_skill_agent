"""Đóng gói một version skill thành một API riêng: tiến trình `pipeline.py serve` ghim đúng version đó.

Tiến trình được tách khỏi lệnh `deploy` (start_new_session) nên vẫn chạy sau khi lệnh kết thúc; pid và cổng
được lưu vào Redis để lần triển khai sau tìm lại và tắt nó. Log của tiến trình ghi ra logs/<deploy_id>.log.
"""

import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

from skillops.config import Settings
from skillops.utils import get_logger

log = get_logger(__name__)

BACKEND_HOST = "127.0.0.1"  # API chỉ mở cho gateway trên cùng máy; client đi qua gateway


class ProcessLauncher:
    def __init__(self, settings: Settings | None = None):
        self.settings = settings or Settings()
        self.log_dir = self.settings.root / "logs"
        self._children: dict[int, subprocess.Popen] = {}  # tiến trình do chính lệnh này bật (để thu dọn zombie)

    def log_file(self, deploy_id: str) -> Path:
        return self.log_dir / f"{deploy_id}.log"

    def free_port(self, used: set[int]) -> int:
        lo, hi = self.settings.api_port_range
        for port in range(lo, hi + 1):
            if port in used:
                continue
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                try:
                    s.bind((BACKEND_HOST, port))
                except OSError:
                    continue
            return port
        raise RuntimeError(f"Hết cổng trống trong API_PORT_RANGE={lo}-{hi}")

    def start(self, version: int, deploy_id: str, port: int) -> int:
        self.log_dir.mkdir(exist_ok=True)
        env = {**os.environ, "SKILL_VERSION": str(version), "DEPLOYMENT_ID": deploy_id}
        env.pop("FORCE_COLOR", None)  # log ra file: không có mã màu
        cmd = [
            sys.executable,
            str(self.settings.root / "pipeline.py"),
            "serve",
            "--host",
            BACKEND_HOST,
            "--port",
            str(port),
        ]
        with open(self.log_file(deploy_id), "ab") as out:
            proc = subprocess.Popen(  # pylint: disable=consider-using-with  # tiến trình sống lâu hơn lệnh deploy
                cmd,
                cwd=self.settings.root,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        self._children[proc.pid] = proc
        log.info(
            "deploy.launch",
            "Đã bật tiến trình API mới",
            deploy_id=deploy_id,
            version=version,
            port=port,
            pid=proc.pid,
            log_file=str(self.log_file(deploy_id).relative_to(self.settings.root)),
        )
        return proc.pid

    def is_running(self, pid: int | None) -> bool:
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
    def _is_our_api(pid: int, port: int) -> bool:
        """Chống tắt nhầm khi pid đã bị hệ điều hành cấp lại cho tiến trình khác."""
        try:
            cmd = subprocess.run(
                ["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True, check=False, timeout=5
            ).stdout
        except (OSError, subprocess.TimeoutExpired):
            return False
        return "pipeline.py serve" in cmd and f"--port {port}" in cmd

    def stop(self, pid: int | None, port: int, grace_s: float = 10) -> bool:
        """SIGTERM cả nhóm tiến trình (uvicorn tắt êm), quá `grace_s` thì SIGKILL. Trả True nếu đã tắt."""
        if not self.is_running(pid):
            return True
        assert pid is not None
        if pid not in self._children and not self._is_our_api(pid, port):
            log.warning("deploy.stop.skipped", "pid không còn là tiến trình API của deployment, không tắt", pid=pid)
            return False
        self._signal(pid, signal.SIGTERM)
        deadline = time.monotonic() + grace_s
        while self.is_running(pid) and time.monotonic() < deadline:
            time.sleep(0.2)
        if self.is_running(pid):
            log.warning("deploy.stop.kill", "Tiến trình không tự tắt, SIGKILL", pid=pid, grace_s=grace_s)
            self._signal(pid, signal.SIGKILL)
            if pid in self._children:
                self._children[pid].wait(timeout=5)
        self._children.pop(pid, None)
        return not self.is_running(pid)

    @staticmethod
    def _signal(pid: int, sig: int) -> None:
        try:
            os.killpg(pid, sig)  # start_new_session: pid cũng là id nhóm, gồm cả script con đang chạy
        except (ProcessLookupError, PermissionError):
            try:
                os.kill(pid, sig)
            except ProcessLookupError:
                pass
