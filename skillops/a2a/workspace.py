"""Không gian tạm trên đĩa của một tiến trình agent A2A.

    <work_dir>/skillops-work/<skill>/<deploy_id>-<pid>/   một tiến trình (có tệp .pid)
        run-xxxxxxxx/                                    một lượt: tệp đầu vào, kho mã,
                                                          graph...; xoá khi lượt xong

`work_dir` lấy từ `skills.<tên>.a2a.work_dir` của file project; trống thì là thư mục
tạm của hệ thống (`tempfile.gettempdir()`, tức `$TMPDIR`). Luôn là thư mục trên đĩa,
không phải RAM: kho mã có thể rất lớn.

Mỗi tiến trình một thư mục riêng, nên bản cũ và bản mới cùng chạy khi blue-green /
canary không đụng lượt của nhau. Lượt kết thúc bình thường thì TaskExecutor xoá thư mục
của lượt; tiến trình chết giữa lượt (kill -9, mất điện) thì thư mục còn lại, và tiến
trình kế tiếp của cùng skill xoá nó lúc khởi động (`reap`): chỉ xoá thư mục mà tiến
trình ghi trong `.pid` đã chết. Tiến trình thoát bình thường thì tự xoá thư mục của
mình.
"""

from __future__ import annotations

import atexit
import os
import re
import shutil
import tempfile
from pathlib import Path

from skillops.utils import LogManager

log = LogManager().get_logger(__name__)

GB = 1 << 30
PID_FILE = ".pid"
SAFE = re.compile(r"[^A-Za-z0-9_.-]")


def pid_alive(pid: int) -> bool:
    """Tiến trình `pid` còn sống (PermissionError: còn sống, của user khác)."""
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class Workspace:
    """Thư mục tạm của một tiến trình agent (xem docstring của module)."""

    def __init__(
        self,
        skill: str,
        root: str | Path | None = None,
        owner: str | None = None,
        min_free_gb: float = 0,
    ) -> None:
        """skill: tên skill (gom thư mục của mọi tiến trình cùng skill); root:
        work_dir (None: thư mục tạm của hệ thống); owner: deploy_id ("dev" nếu
        chạy thử); min_free_gb: đĩa trống tối thiểu để nhận lượt mới."""
        base = Path(root).expanduser() if root else Path(tempfile.gettempdir())
        self.base = base / "skillops-work" / SAFE.sub("_", skill or "agent")
        self.min_free = int(float(min_free_gb or 0) * GB)
        self.dir = self.base / f"{SAFE.sub('_', owner or 'dev')}-{os.getpid()}"
        self.dir.mkdir(parents=True, exist_ok=True)
        (self.dir / PID_FILE).write_text(str(os.getpid()), encoding="utf-8")
        atexit.register(
            self.close
        )  # tắt bình thường (sau blue-green): xoá thư mục mình

    def close(self) -> None:
        """Xoá thư mục của tiến trình này (khi thoát)."""
        shutil.rmtree(self.dir, ignore_errors=True)

    def reap(self) -> list[Path]:
        """Xoá thư mục của các tiến trình đã chết (cùng skill); trả các thư mục đã
        xoá.
        """
        removed = []
        for d in sorted(self.base.iterdir()):
            if d == self.dir or not d.is_dir():
                continue
            try:
                pid = int((d / PID_FILE).read_text(encoding="utf-8").strip())
            except (OSError, ValueError):
                pid = 0
            if not pid_alive(pid):
                shutil.rmtree(d, ignore_errors=True)
                removed.append(d)
        if removed:
            log.info(
                "a2a.workspace.reaped",
                "Đã xoá thư mục tạm của tiến trình đã chết",
                count=len(removed),
                base=str(self.base),
            )
        return removed

    def new_run(self) -> Path:
        """Thư mục mới cho một lượt."""
        return Path(tempfile.mkdtemp(prefix="run-", dir=self.dir))

    def free_bytes(self) -> int:
        """Dung lượng còn trống của ổ chứa không gian tạm."""
        return shutil.disk_usage(self.dir).free

    def room_problem(self) -> str | None:
        """Lý do không nhận thêm lượt (đĩa trống dưới min_free_gb); None nếu đủ chỗ."""
        if not self.min_free:
            return None
        free = self.free_bytes()
        if free >= self.min_free:
            return None
        return (
            f"Không gian tạm còn {free / GB:.1f} GB, dưới mức tối thiểu "
            f"{self.min_free / GB:.0f} GB"
        )
