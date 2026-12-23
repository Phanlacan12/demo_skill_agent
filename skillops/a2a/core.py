"""Lõi A2A, không phụ thuộc kiểu truyền: task, hàng task, A2–A4.

`A2ACore.dispatch(method, params)` trả `result` của JSON-RPC hoặc ném `RpcFault`.
server.py (JSON-RPC của deployment) và gateway gRPC của project cùng gọi lõi này
(docs/chuan-hoa-a2a.md, H9).

Mô hình chạy theo hợp đồng: SendMessage trả Task ngay (SUBMITTED), việc chạy nền
qua `runner(task)`; tiến độ và kết quả báo bằng callback P3 (`statusUpdate`) qua
`Notifier`. Gửi lại cùng `messageId` trả task cũ; đủ `maxActiveTasks` -> -32005.
"""

from __future__ import annotations

import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Protocol

from skillops.a2a.card import AgentCard
from skillops.a2a.command import RunCommand, run_part
from skillops.utils import LogManager

log = LogManager().get_logger(__name__)

MAX_LABEL = 200


class State(StrEnum):
    """Trạng thái task A2A 1.0."""

    SUBMITTED = "TASK_STATE_SUBMITTED"
    WORKING = "TASK_STATE_WORKING"
    COMPLETED = "TASK_STATE_COMPLETED"
    FAILED = "TASK_STATE_FAILED"
    CANCELED = "TASK_STATE_CANCELED"

    @property
    def active(self) -> bool:
        """Task còn chạy (chưa tới trạng thái cuối)."""
        return self in (State.SUBMITTED, State.WORKING)


class RpcCode:
    """Mã lỗi JSON-RPC của hợp đồng."""

    TASK_NOT_FOUND = -32001  # cũng là mã khi sai X-API-Key (kèm HTTP 401)
    BUSY = -32005
    PARSE = -32700
    INVALID_REQUEST = -32600
    METHOD_NOT_FOUND = -32601
    INVALID_PARAMS = -32602


class RpcFault(Exception):
    """Lỗi giao thức trả cho bên gọi (không phải lỗi nghiệp vụ của lượt chạy)."""

    def __init__(self, code: int, message: str, http_status: int = 200) -> None:
        """code: RpcCode; http_status: mã HTTP khi trả qua JSON-RPC."""
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status


class Notifier(Protocol):
    """Gửi một callback P3 (`statusUpdate`) về nền tảng."""

    def send(self, body: dict[str, Any]) -> None:
        """Gửi body (StatusUpdateEvent); lỗi mạng tự xử lý, không ném ra."""


@dataclass(frozen=True)
class Outcome:
    """Kết quả một lượt: ok + các khe đã ghi, hoặc ErrorDocument."""

    ok: bool
    slots: tuple[str, ...] = ()
    error: dict[str, Any] | None = None


def now_iso() -> str:
    """Thời điểm hiện tại, ISO 8601 UTC dạng `...Z`."""
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


class Task:
    """Một task A2A: lệnh, trạng thái, callback; an toàn luồng."""

    def __init__(self, cmd: RunCommand, notifier: Notifier) -> None:
        """cmd: lệnh ar.run.v1; notifier: kênh callback của task."""
        self.id = str(uuid.uuid4())
        self.context_id = str(uuid.uuid4())
        self.cmd = cmd
        self.notifier = notifier
        self.state = State.SUBMITTED
        self.at = now_iso()
        self.usage: dict[str, Any] | None = None
        self._canceled = threading.Event()
        self._lock = threading.Lock()

    @property
    def canceled(self) -> bool:
        """Nền tảng đã huỷ task."""
        return self._canceled.is_set()

    def view(self) -> dict[str, Any]:
        """Task A2A trả trong `result` của SendMessage / GetTask / CancelTask."""
        return {
            "id": self.id,
            "contextId": self.context_id,
            "status": {"state": self.state.value, "timestamp": self.at},
        }

    def transition(self, state: State, *, final: bool = False, **meta: Any) -> bool:
        """Chuyển trạng thái và gửi callback; task đã kết thúc thì bỏ qua (False)."""
        with self._lock:
            if not self.state.active:
                return False
            self.state, self.at = state, now_iso()
            update: dict[str, Any] = {
                "taskId": self.id,
                "contextId": self.context_id,
                "final": final,
                "status": {"state": state.value, "timestamp": self.at},
            }
        if meta:
            update["metadata"] = meta
        self.notifier.send({"statusUpdate": update})
        return True

    def progress(
        self,
        milestone: str,
        label: str,
        done: int | None = None,
        total: int | None = None,
        usage: dict[str, Any] | None = None,
    ) -> None:
        """Callback đang chạy; usage cộng dồn được giữ và gửi kèm mọi callback sau."""
        prog: dict[str, Any] = {"milestone": milestone, "stepLabel": label[:MAX_LABEL]}
        if total:
            prog.update(done=done or 0, total=total)
        if usage is not None:
            self.usage = usage
        extra: dict[str, Any] = {"usage": self.usage} if self.usage else {}
        self.transition(State.WORKING, progress=prog, **extra)

    def finish(self, outcome: Outcome | None) -> None:
        """Callback cuối: COMPLETED (kèm khe đã ghi) hoặc FAILED (kèm mã lỗi).

        outcome None: lượt dừng vì bị huỷ (đã báo CANCELED lúc huỷ).
        """
        if outcome is None:
            return
        extra: dict[str, Any] = {"usage": self.usage} if self.usage else {}
        if outcome.ok:
            self.transition(
                State.COMPLETED, final=True, slotsWritten=list(outcome.slots), **extra
            )
            return
        err = outcome.error or {}
        self.transition(
            State.FAILED,
            final=True,
            errorCode=err.get("errorCode"),
            retryable=err.get("retryable"),
            **({"usage": err["usage"]} if err.get("usage") else extra),
        )

    def cancel(self) -> None:
        """Nền tảng huỷ: đặt cờ cho runner và báo CANCELED."""
        self._canceled.set()
        self.transition(State.CANCELED, final=True)


class TaskRegistry:
    """Task trong bộ nhớ; một messageId chỉ tạo một task (gửi lặp -> task cũ)."""

    def __init__(self, max_active: int) -> None:
        """max_active: `limits.maxActiveTasks` của card."""
        self.max_active = max_active
        self._tasks: dict[str, Task] = {}
        self._by_message: dict[str, str] = {}
        self._lock = threading.Lock()

    def by_message(self, message_id: str) -> Task | None:
        """Task đã tạo cho messageId (None nếu chưa có)."""
        with self._lock:
            tid = self._by_message.get(message_id)
            return self._tasks.get(tid) if tid else None

    def get(self, task_id: str) -> Task | None:
        """Task theo id."""
        with self._lock:
            return self._tasks.get(task_id)

    def admit(self, message_id: str, task: Task) -> bool:
        """Nhận task nếu còn chỗ (số task đang chạy < max_active)."""
        with self._lock:
            if self._count_active() >= self.max_active:
                return False
            self._tasks[task.id] = task
            if message_id:
                self._by_message[message_id] = task.id
            return True

    def _count_active(self) -> int:
        """Số task chưa kết thúc (gọi khi đã giữ khoá)."""
        return sum(t.state.active for t in self._tasks.values())

    def stats(self) -> dict[str, int]:
        """Số task theo nhóm: active, completed, failed, canceled (cho heartbeat)."""
        with self._lock:
            states = [t.state for t in self._tasks.values()]
        return {
            "active": sum(s.active for s in states),
            "completed": states.count(State.COMPLETED),
            "failed": states.count(State.FAILED),
            "canceled": states.count(State.CANCELED),
        }


Runner = Callable[[Task], Outcome | None]
NotifierFactory = Callable[[dict[str, Any]], Notifier]
Starter = Callable[[Callable[[], None]], None]


def thread_starter(fn: Callable[[], None]) -> None:
    """Chạy fn trong một luồng daemon (mặc định của A2ACore)."""
    threading.Thread(target=fn, daemon=True).start()


class A2ACore:
    """A2 SendMessage, A3 GetTask, A4 CancelTask trên một TaskRegistry."""

    def __init__(
        self,
        card: AgentCard,
        runner: Runner,
        notifier_factory: NotifierFactory,
        start: Starter = thread_starter,
        room_check: Callable[[], str | None] | None = None,
    ) -> None:
        """runner(task) chạy trọn một lượt; notifier_factory(pushNotificationConfig)
        dựng kênh callback; start chạy nền (thay được khi test); room_check(): lý do
        không nhận thêm lượt (vd thiếu chỗ đĩa) hoặc None (tuỳ chọn) -> -32005."""
        self.card = card
        self.room_check = room_check
        self.runner = runner
        self.notifier_factory = notifier_factory
        self.start = start
        self.registry = TaskRegistry(card.max_active)

    def dispatch(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """Gọi đúng phương thức; RpcFault nếu không hỗ trợ."""
        handlers = {
            "SendMessage": self.send_message,
            "GetTask": self.get_task,
            "CancelTask": self.cancel_task,
        }
        handler = handlers.get(method)
        if handler is None:
            raise RpcFault(RpcCode.METHOD_NOT_FOUND, f"Không hỗ trợ {method}")
        return handler(params)

    def send_message(self, params: dict[str, Any]) -> dict[str, Any]:
        """Nhận lệnh, tạo task, chạy nền; trả Task (SUBMITTED)."""
        msg = params.get("message") or {}
        mid = str(msg.get("messageId") or "")
        if mid and (seen := self.registry.by_message(mid)) is not None:
            return seen.view()
        run = run_part(msg)
        if run is None:
            raise RpcFault(RpcCode.INVALID_PARAMS, "Thiếu data part ar.run.v1")
        cmd = RunCommand(run)
        if (cmd.agent_code, cmd.agent_version) != (self.card.code, self.card.version):
            raise RpcFault(
                RpcCode.INVALID_PARAMS,
                f"Lệnh cho {cmd.agent_code}@{cmd.agent_version}, agent là "
                f"{self.card.code}@{self.card.version}",
            )
        if self.room_check is not None and (why := self.room_check()):
            log.warning("a2a.task.no_room", "Không nhận lượt mới", reason=why)
            raise RpcFault(RpcCode.BUSY, f"Agent đang bận: {why}")
        push = (params.get("configuration") or {}).get("pushNotificationConfig")
        task = Task(cmd, self.notifier_factory(push or {}))
        if not self.registry.admit(mid, task):
            raise RpcFault(RpcCode.BUSY, "Agent đang bận (đủ maxActiveTasks)")
        log.info(
            "a2a.task.submitted",
            "Nhận lượt chạy",
            task_id=task.id,
            command_id=cmd.command_id,
        )
        submitted = task.view()  # chụp trước khi chạy: trả SUBMITTED như hợp đồng
        self.start(lambda: self._run(task))
        return submitted

    def _run(self, task: Task) -> None:
        """Chạy runner rồi gửi callback cuối.

        Lỗi lọt ra ngoài runner (runner chuẩn tự bắt mọi lỗi) vẫn báo FAILED cho nền
        tảng, rồi ném tiếp để luồng ghi traceback.
        """
        crashed = True
        outcome: Outcome | None = None
        try:
            outcome = self.runner(task)
            crashed = False
        finally:
            if crashed:
                log.error(
                    "a2a.task.crashed", "Runner lỗi ngoài dự kiến", task_id=task.id
                )
                outcome = Outcome(
                    False, error={"errorCode": "internal", "retryable": False}
                )
            task.finish(outcome)
            log.info(
                "a2a.task.finished",
                "Lượt chạy kết thúc",
                task_id=task.id,
                state=task.state.value,
            )

    def _task(self, params: dict[str, Any]) -> Task:
        """Task theo `params.id`; RpcFault -32001 nếu không có."""
        task = self.registry.get(str(params.get("id") or ""))
        if task is None:
            raise RpcFault(RpcCode.TASK_NOT_FOUND, "Không có task")
        return task

    def get_task(self, params: dict[str, Any]) -> dict[str, Any]:
        """Trạng thái task."""
        return self._task(params).view()

    def cancel_task(self, params: dict[str, Any]) -> dict[str, Any]:
        """Huỷ task (runner dừng ở điểm kiểm tra kế tiếp)."""
        task = self._task(params)
        task.cancel()
        log.info("a2a.task.canceled", "Nền tảng huỷ lượt chạy", task_id=task.id)
        return task.view()
