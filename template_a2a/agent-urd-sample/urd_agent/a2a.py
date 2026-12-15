"""Giao tiếp A2A 1.0 (dự thảo mục 2): A1 Agent Card, A2–A4 JSON-RPC (SendMessage, GetTask, CancelTask), callback.
Dịch giữa giao thức và use case; không chứa nghiệp vụ."""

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
from urd_agent import EXT
from urd_agent.application import ReviewUrd, RunCommand
from urd_agent.infrastructure import PushNotifier

MAX_BODY = 262144  # = limits.maxRequestBytes trong agent-card.yaml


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
    api_key: str


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


# ── A1: Agent Card (agent-card.yaml) ────────────────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class AgentCard:
    """Card A2A nạp từ YAML; `params` của extension Agent Review là khai báo agent (AgentReviewExtension). Mã / phiên bản agent lấy từ đây."""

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

    def with_llm_access(
        self,
        key_id: str = "",
        public_jwk: dict[str, Any] | None = None,
        cli: bool = False,
        cli_login: bool = False,
    ) -> AgentCard:
        """Điền khoá công khai cho llmAccess.direct (từ khoá bí mật của agent). Không có khoá → chỉ còn chế độ gateway.
        Không có Claude CLI → bỏ claude_cli khỏi providerTypes; không có đăng nhập CLI riêng → bỏ selfCredential.
        """
        card = json.loads(json.dumps(self.raw))
        ext = next(e for e in card["capabilities"]["extensions"] if e["uri"] == EXT)
        access = ext["params"].get("llmAccess")
        if access is None:
            return AgentCard(card)
        if (
            "direct" not in access["modes"]
        ):  # card chỉ gateway / none (vd agent-card-gateway.yaml): không có khoá để điền
            return AgentCard(card)
        if public_jwk:
            d = access["direct"]
            d["credentialEncryption"].update(keyId=key_id, publicKeyJwk=public_jwk)
            if not cli:
                d["providerTypes"] = [
                    x for x in d["providerTypes"] if x != "claude_cli"
                ]
            d["selfCredential"] = [
                x
                for x in d.get("selfCredential") or []
                if cli and cli_login and x in d["providerTypes"]
            ]
            if not d["selfCredential"]:
                d.pop("selfCredential")
        else:
            if "gateway" not in access["modes"] and "none" not in access["modes"]:
                raise RuntimeError(
                    "Card chỉ khai direct (không dùng LLM gateway): cần AGENT_LLM_PRIVATE_KEY_FILE để mở "
                    "khoá API nền tảng giao"
                )
            access["modes"] = [m for m in access["modes"] if m != "direct"]
            access.pop("direct", None)
        return AgentCard(card)

    @property
    def direct_providers(self) -> tuple[str, ...]:
        return tuple(
            ((self.params.get("llmAccess") or {}).get("direct") or {}).get(
                "providerTypes"
            )
            or ()
        )

    @property
    def llm_modes(self) -> tuple[str, ...]:
        return tuple((self.params.get("llmAccess") or {}).get("modes") or ("gateway",))

    @property
    def self_credential(self) -> tuple[str, ...]:
        return tuple(
            ((self.params.get("llmAccess") or {}).get("direct") or {}).get(
                "selfCredential"
            )
            or ()
        )

    def render(self, public_url: str) -> dict[str, Any]:
        card = json.loads(json.dumps(self.raw))
        for itf in card["supportedInterfaces"]:
            itf["url"] = f"{public_url}/a2a"
        return card


# ── task A2A ────────────────────────────────────────────────────────────────────────────────────────────────────────
class Task:
    def __init__(self, cmd: RunCommand, notifier: PushNotifier):
        self.id, self.context_id = str(uuid.uuid4()), str(uuid.uuid4())
        self.cmd, self.notifier = cmd, notifier
        self.state, self.at = State.SUBMITTED, _now()
        self.canceled = False
        self.usage: dict[str, Any] | None = None

    def view(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "contextId": self.context_id,
            "status": {"state": self.state.value, "timestamp": self.at},
        }

    def transition(self, state: State, *, final: bool = False, **metadata: Any) -> None:
        if not self.state.active:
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
        """Callback đang chạy; usage (1.3.0) = usage cộng dồn tới lúc gửi — giữ lại để gửi kèm mọi callback sau."""
        p: dict[str, Any] = {"milestone": milestone, "stepLabel": label[:200]}
        if total:
            p.update(done=done or 0, total=total)
        if usage is not None:
            self.usage = usage
        self.transition(
            State.WORKING, progress=p, **({"usage": self.usage} if self.usage else {})
        )

    def cancel(self) -> None:
        self.canceled = True
        self.transition(State.CANCELED, final=True)


class TaskRegistry:
    """Task trong bộ nhớ, an toàn luồng; một messageId chỉ tạo một task (gửi lặp → task cũ)."""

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
        return self._tasks.get(task_id)

    def admit(self, message_id: str, task: Task) -> bool:
        with self._lock:
            if sum(t.state.active for t in self._tasks.values()) >= self.max_active:
                return False
            self._tasks[task.id], self._by_message[message_id] = task, task.id
            return True


def run_task(task: Task, review: ReviewUrd) -> None:
    outcome = review.execute(task.cmd, task.progress, lambda: task.canceled)
    if outcome is None:
        return
    if outcome.ok:
        task.transition(State.COMPLETED, final=True, slotsWritten=list(outcome.slots))
    else:
        err = outcome.error or {}
        task.transition(
            State.FAILED,
            final=True,
            errorCode=err.get("errorCode"),
            retryable=err.get("retryable"),
        )


# ── A2–A4: JSON-RPC ─────────────────────────────────────────────────────────────────────────────────────────────────
def _ok(rid: Any, result: dict[str, Any]) -> JSONResponse:
    return JSONResponse({"jsonrpc": "2.0", "id": rid, "result": result})


def _err(rid: Any, code: int, message: str, status: int = 200) -> JSONResponse:
    return JSONResponse(
        {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}},
        status_code=status,
    )


def _run_part(message: dict[str, Any]) -> dict[str, Any] | None:
    return next(
        (
            p["data"]
            for p in message.get("parts") or []
            if isinstance(p.get("data"), dict)
            and p["data"].get("schema") == "ar.run.v1"
        ),
        None,
    )


def create_app(
    s: Settings,
    spec: AgentCard,
    review: ReviewUrd,
    start: Callable[[Callable[[], None]], None] | None = None,
) -> FastAPI:
    """`start` chạy task nền (mặc định: một luồng daemon) — thay được khi test."""
    start = start or (lambda fn: threading.Thread(target=fn, daemon=True).start())
    registry, card = TaskRegistry(spec.max_active), spec.render(s.public_url)
    app = FastAPI(title=spec.code, docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/.well-known/agent-card.json")
    def get_card() -> dict[str, Any]:
        return card

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "UP"}

    def send_message(rid: Any, params: dict[str, Any]) -> JSONResponse:
        msg = params.get("message") or {}
        mid = str(msg.get("messageId") or "")
        if (
            seen := registry.by_message(mid)
        ) is not None:  # gửi lại cùng messageId → task cũ
            return _ok(rid, seen.view())
        run = _run_part(msg)
        if (
            run is None
            or run.get("agentCode") != spec.code
            or run.get("agentVersion") != spec.version
        ):
            return _err(
                rid,
                RpcError.INVALID_PARAMS,
                "Thiếu ar.run.v1 hoặc sai agentCode / agentVersion",
            )
        push = (params.get("configuration") or {}).get("pushNotificationConfig") or {}
        task = Task(RunCommand(run), PushNotifier(push))
        if not registry.admit(mid, task):
            return _err(rid, RpcError.BUSY, "Agent đang bận (đủ maxActiveTasks)")
        start(lambda: run_task(task, review))
        return _ok(rid, task.view())

    def get_task(rid: Any, params: dict[str, Any]) -> JSONResponse:
        task = registry.get(str(params.get("id") or ""))
        return (
            _ok(rid, task.view())
            if task
            else _err(rid, RpcError.TASK_NOT_FOUND, "Không có task")
        )

    def cancel_task(rid: Any, params: dict[str, Any]) -> JSONResponse:
        task = registry.get(str(params.get("id") or ""))
        if task is None:
            return _err(rid, RpcError.TASK_NOT_FOUND, "Không có task")
        task.cancel()
        return _ok(rid, task.view())

    methods = {
        "SendMessage": send_message,
        "GetTask": get_task,
        "CancelTask": cancel_task,
    }

    @app.post("/a2a")
    async def a2a(request: Request) -> JSONResponse:
        if not s.api_key or not secrets.compare_digest(
            request.headers.get("x-api-key", ""), s.api_key
        ):
            return _err(None, RpcError.TASK_NOT_FOUND, "X-API-Key sai hoặc thiếu", 401)
        raw = await request.body()
        if len(raw) > MAX_BODY:
            return _err(None, RpcError.INVALID_REQUEST, "Thân yêu cầu quá lớn", 413)
        try:
            req = json.loads(raw)
        except ValueError:
            return _err(None, RpcError.PARSE, "Không phải JSON")
        rid, method = req.get("id"), req.get("method")
        handler = methods.get(method)
        if handler is None:
            return _err(rid, RpcError.METHOD_NOT_FOUND, f"Không hỗ trợ {method}")
        return handler(rid, req.get("params") or {})

    return app
