"""Giao tiếp A2A 1.0 theo hợp đồng agent-a2a/v1 1.8.0 — chép từ agent-urd-sample/urd_agent/a2a.py:
A1 Agent Card, A0 /health, A2–A4 JSON-RPC (SendMessage, GetTask, CancelTask), P3 callback qua PushNotifier.
Dịch giữa giao thức và use case; không chứa nghiệp vụ.

Khác bản mẫu: nhận tối đa hai khoá X-API-Key (hiện tại + sắp dùng, để đổi khoá không gián đoạn); Task trả `kind: task`;
trần thân yêu cầu lấy từ `limits.maxRequestBytes` của card.
"""

from __future__ import annotations

import json
import secrets
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from skillops.a2a import EXT
from skillops.a2a.application import ClassifyDocs, RunCommand
from skillops.a2a.infrastructure import PushNotifier
from skillops.utils import get_logger

log = get_logger(__name__)


class State(StrEnum):
    SUBMITTED = "TASK_STATE_SUBMITTED"
    WORKING = "TASK_STATE_WORKING"
    COMPLETED = "TASK_STATE_COMPLETED"
    FAILED = "TASK_STATE_FAILED"
    CANCELED = "TASK_STATE_CANCELED"

    @property
    def active(self) -> bool:
        return self in (State.SUBMITTED, State.WORKING)


class RpcError:
    TASK_NOT_FOUND = -32001  # cũng là mã khi sai X-API-Key (kèm HTTP 401)
    BUSY = -32005
    PARSE = -32700
    INVALID_REQUEST = -32600
    METHOD_NOT_FOUND = -32601
    INVALID_PARAMS = -32602


@dataclass(frozen=True)
class Settings:
    public_url: str
    api_keys: tuple[str, ...]  # AR_API_KEY (+ AR_API_KEY_NEXT); rỗng → mọi lời gọi /a2a bị 401

    def accepts(self, given: str) -> bool:
        """So thời gian hằng với từng khoá; không dừng sớm để không lộ khoá nào khớp."""
        ok = False
        for key in self.api_keys:
            ok |= bool(key) and secrets.compare_digest(given.encode(), key.encode())
        return ok


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


# ── A1: Agent Card ───────────────────────────────────────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class AgentCard:
    """Card A2A nạp từ YAML (agent/build/agent-card.yaml); `params` của extension là AgentReviewExtension."""

    raw: dict[str, Any]

    @property
    def params(self) -> dict[str, Any]:
        ext = next(e for e in self.raw["capabilities"]["extensions"] if e["uri"] == EXT)
        return ext["params"]

    @property
    def code(self) -> str:
        return self.params["agentCode"]

    @property
    def version(self) -> str:
        return self.params["agentVersion"]

    @property
    def max_active(self) -> int:
        return int(self.params["limits"]["maxActiveTasks"])

    @property
    def max_request_bytes(self) -> int:
        return int(self.params["limits"]["maxRequestBytes"])

    @property
    def llm_modes(self) -> tuple[str, ...]:
        return tuple((self.params.get("llmAccess") or {}).get("modes") or ("gateway",))

    @property
    def direct_providers(self) -> tuple[str, ...]:
        return tuple(((self.params.get("llmAccess") or {}).get("direct") or {}).get("providerTypes") or ())

    def with_llm_access(self, key_id: str, public_jwk: dict[str, Any] | None) -> AgentCard:
        """Điền khoá công khai cho llmAccess.direct. Card chỉ khai [direct] mà không có khoá → không khởi động."""
        card = json.loads(json.dumps(self.raw))
        ext = next(e for e in card["capabilities"]["extensions"] if e["uri"] == EXT)
        access = ext["params"].get("llmAccess") or {}
        if "direct" not in access.get("modes", []):
            return AgentCard(card)
        if not public_jwk:
            raise RuntimeError(
                "Card chỉ khai llmAccess.modes [direct] (không dùng LLM gateway): cần AGENT_LLM_PRIVATE_KEY_FILE "
                "(khoá RSA ≥ 3072 bit) để mở khoá AI nền tảng giao"
            )
        access["direct"]["credentialEncryption"].update(keyId=key_id, publicKeyJwk=public_jwk)
        return AgentCard(card)

    def render(self, public_url: str) -> dict[str, Any]:
        card = json.loads(json.dumps(self.raw))
        for itf in card["supportedInterfaces"]:
            itf["url"] = f"{public_url}/a2a"
        return card


# ── task A2A ─────────────────────────────────────────────────────────────────────────────────────────────────────────
class Task:
    def __init__(self, cmd: RunCommand, notifier: PushNotifier):
        self.id, self.context_id = str(uuid.uuid4()), str(cmd.correlation.get("commandId") or uuid.uuid4())
        self.cmd, self.notifier = cmd, notifier
        self.state, self.at = State.SUBMITTED, _now()
        self.canceled = False
        self.usage: dict[str, Any] | None = None
        self._lock = threading.Lock()

    def view(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "contextId": self.context_id,
            "kind": "task",
            "status": {"state": self.state.value, "timestamp": self.at},
        }

    def transition(self, state: State, *, final: bool = False, **metadata: Any) -> None:
        with self._lock:
            if not self.state.active:  # đã kết thúc: không gửi thêm (vd kết quả về sau khi đã huỷ)
                return
            self.state, self.at = state, _now()
            update: dict[str, Any] = {
                "taskId": self.id,
                "contextId": self.context_id,
                "final": final,
                "status": {"state": state.value, "timestamp": self.at},
            }
        if metadata:
            update["metadata"] = metadata
        self.notifier.send({"statusUpdate": update})

    def progress(
        self,
        milestone: str,
        label: str,
        done: int | None = None,
        total: int | None = None,
        usage: dict[str, Any] | None = None,
    ) -> None:
        """Callback đang chạy; usage = ảnh chụp cộng dồn (bắt buộc với directLlm sau mỗi bước có gọi LLM)."""
        p: dict[str, Any] = {"milestone": milestone, "stepLabel": label[:200]}
        if total:
            p.update(done=done or 0, total=total)
        if usage is not None:
            self.usage = usage
        metadata: dict[str, Any] = {"progress": p}
        if self.usage:
            metadata["usage"] = self.usage
        self.transition(State.WORKING, **metadata)

    def cancel(self) -> None:
        self.canceled = True
        self.transition(State.CANCELED, final=True)


class TaskRegistry:
    """Task trong bộ nhớ, an toàn luồng; một messageId chỉ tạo một task (gửi lặp → task cũ).

    Trạng thái không chia sẻ giữa các bản chạy → service chạy đúng 1 bản (replica), như agent mẫu.
    """

    def __init__(self, max_active: int):
        self.max_active = max_active
        self._tasks: dict[str, Task] = {}
        self._by_message: dict[str, str] = {}
        self._lock = threading.Lock()

    def by_message(self, message_id: str) -> Task | None:
        with self._lock:
            tid = self._by_message.get(message_id)
            return self._tasks.get(tid) if tid else None

    def get(self, task_id: str) -> Task | None:
        with self._lock:
            return self._tasks.get(task_id)

    def admit(self, message_id: str, task: Task) -> Task | None:
        """Nhận task mới → None; trùng messageId (gửi đồng thời) → task cũ; đủ maxActiveTasks → ném BusyError."""
        with self._lock:
            if (tid := self._by_message.get(message_id)) is not None:
                return self._tasks[tid]
            if sum(t.state.active for t in self._tasks.values()) >= self.max_active:
                raise BusyError
            self._tasks[task.id], self._by_message[message_id] = task, task.id
            return None


class BusyError(Exception):
    pass


def run_task(task: Task, use_case: ClassifyDocs) -> None:
    outcome = use_case.execute(task.cmd, task.progress, lambda: task.canceled)
    if outcome is None:
        return
    if outcome.ok:
        task.transition(State.COMPLETED, final=True, slotsWritten=list(outcome.slots))
    else:
        task.transition(State.FAILED, final=True)


# ── A2–A4: JSON-RPC ──────────────────────────────────────────────────────────────────────────────────────────────────
def _ok(rid: Any, result: dict[str, Any]) -> JSONResponse:
    return JSONResponse({"jsonrpc": "2.0", "id": rid, "result": result})


def _err(rid: Any, code: int, message: str, status: int = 200) -> JSONResponse:
    return JSONResponse({"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}}, status_code=status)


def _run_part(message: dict[str, Any]) -> dict[str, Any] | None:
    return next(
        (
            p["data"]
            for p in message.get("parts") or []
            if isinstance(p, dict) and isinstance(p.get("data"), dict) and p["data"].get("schema") == "ar.run.v1"
        ),
        None,
    )


def create_app(
    s: Settings,
    spec: AgentCard,
    use_case: ClassifyDocs,
    start: Callable[[Callable[[], None]], None] | None = None,
) -> FastAPI:
    """`start` chạy task nền (mặc định: một luồng daemon) — thay được khi test."""
    start = start or (lambda fn: threading.Thread(target=fn, daemon=True).start())
    registry, card = TaskRegistry(spec.max_active), spec.render(s.public_url)
    max_body = spec.max_request_bytes
    app = FastAPI(title=spec.code, docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/.well-known/agent-card.json")
    def get_card() -> dict[str, Any]:
        return card

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "UP"}

    def send_message(rid: Any, params: dict[str, Any]) -> JSONResponse:  # pylint: disable=too-many-return-statements
        msg = params.get("message") or {}
        mid = str(msg.get("messageId") or "")
        if not mid:
            return _err(rid, RpcError.INVALID_PARAMS, "missing message.messageId")
        if (seen := registry.by_message(mid)) is not None:  # gửi lại cùng messageId → task cũ, không chạy lần hai
            return _ok(rid, seen.view())
        run = _run_part(msg)
        if run is None or run.get("agentCode") != spec.code or run.get("agentVersion") != spec.version:
            return _err(rid, RpcError.INVALID_PARAMS, "missing ar.run.v1 or wrong agentCode / agentVersion")
        corr = run.get("correlation") or {}
        if not corr.get("commandId"):
            return _err(rid, RpcError.INVALID_PARAMS, "ar.run.v1 has no correlation.commandId")
        push = (params.get("configuration") or {}).get("pushNotificationConfig") or {}
        task = Task(RunCommand(run), PushNotifier(push))
        try:
            if (existing := registry.admit(mid, task)) is not None:
                return _ok(rid, existing.view())
        except BusyError:
            return _err(rid, RpcError.BUSY, "busy")
        log.info("a2a.task.submitted", "Nhận việc", task_id=task.id, command_id=corr.get("commandId"))
        submitted = task.view()  # chụp TRƯỚC khi chạy nền: hợp đồng trả SUBMITTED, luồng nền có thể đã sang WORKING
        start(lambda: run_task(task, use_case))
        return _ok(rid, submitted)

    def get_task(rid: Any, params: dict[str, Any]) -> JSONResponse:
        task = registry.get(str(params.get("id") or ""))
        return _ok(rid, task.view()) if task else _err(rid, RpcError.TASK_NOT_FOUND, "task not found")

    def cancel_task(rid: Any, params: dict[str, Any]) -> JSONResponse:
        task = registry.get(str(params.get("id") or ""))
        if task is None:
            return _err(rid, RpcError.TASK_NOT_FOUND, "task not found")
        task.cancel()
        return _ok(rid, task.view())

    methods = {"SendMessage": send_message, "GetTask": get_task, "CancelTask": cancel_task}

    @app.post("/a2a")
    async def a2a(request: Request) -> JSONResponse:  # pylint: disable=too-many-return-statements  # bảng mã lỗi 4.4
        if not s.accepts(request.headers.get("x-api-key", "")):
            return _err(None, RpcError.TASK_NOT_FOUND, "invalid or missing X-API-Key", 401)
        if int(request.headers.get("content-length") or 0) > max_body:
            return _err(None, RpcError.INVALID_REQUEST, "request body too large", 413)
        raw = await request.body()
        if len(raw) > max_body:
            return _err(None, RpcError.INVALID_REQUEST, "request body too large", 413)
        try:
            req = json.loads(raw)
        except ValueError:
            return _err(None, RpcError.PARSE, "parse error")
        if not isinstance(req, dict) or req.get("jsonrpc") != "2.0":
            return _err(None, RpcError.INVALID_REQUEST, "invalid request")
        rid, method = req.get("id"), req.get("method")
        handler = methods.get(str(method))
        if handler is None:
            return _err(rid, RpcError.METHOD_NOT_FOUND, "method not found")
        params = req.get("params")
        return handler(rid, params if isinstance(params, dict) else {})

    return app
