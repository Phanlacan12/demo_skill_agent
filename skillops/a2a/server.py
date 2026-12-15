"""JSON-RPC A2A của một deployment (mặt trong, theo template agent-urd-sample).

    A1  GET  /.well-known/agent-card.json   mở
    A0  GET  /health                        mở: {"status": "UP", ...}
    A2–A4 POST /a2a                         X-API-Key: SendMessage, GetTask, CancelTask

Sai / thiếu X-API-Key -> HTTP 401 + -32001 (hợp đồng 1.6.0). Nhận nhiều khoá cùng lúc
(xoay khoá: khoá mới + khoá cũ). Thân vượt `limits.maxRequestBytes` -> HTTP 413.
"""

# Không dùng `from __future__ import annotations`: FastAPI cần annotation thật.

import json
import secrets
import time
import uuid
from collections.abc import Callable, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from skillops.a2a.core import A2ACore, RpcCode, RpcFault
from skillops.utils import LogManager

log = LogManager().get_logger(__name__)

API_KEY_HEADER = "x-api-key"
MIN_KEY_LEN = 32


@dataclass(frozen=True)
class ServerSettings:
    """public_url: gốc URL agent công bố trong card; api_keys: các khoá nhận."""

    public_url: str
    api_keys: tuple[str, ...]

    def __post_init__(self) -> None:
        """Bỏ khoá rỗng; khoá ngắn hơn MIN_KEY_LEN -> ValueError (hợp đồng 1.6.0)."""
        keys = tuple(k for k in self.api_keys if k)
        if short := [k for k in keys if len(k) < MIN_KEY_LEN]:
            raise ValueError(
                f"X-API-Key phải dài ≥ {MIN_KEY_LEN} ký tự ({len(short)} khoá quá ngắn)"
            )
        object.__setattr__(self, "api_keys", keys)
        object.__setattr__(self, "public_url", self.public_url.rstrip("/"))

    def accepts(self, key: str) -> bool:
        """Khoá đúng một trong các khoá nhận (so thời gian hằng, so hết mọi khoá)."""
        ok = False
        for expected in self.api_keys:
            ok |= secrets.compare_digest(key.encode(), expected.encode())
        return ok


def parse_rpc(raw: bytes, max_bytes: int) -> tuple[Any, str, dict[str, Any]]:
    """Thân request JSON-RPC -> (id, method, params); sai khuôn / quá cỡ -> RpcFault.

    Dùng chung cho deployment (server.py) và mặt tiền của gateway.
    """
    if len(raw) > max_bytes:
        raise RpcFault(RpcCode.INVALID_REQUEST, "Thân yêu cầu quá lớn", 413)
    try:
        req = json.loads(raw)
    except ValueError:
        raise RpcFault(RpcCode.PARSE, "Không phải JSON") from None
    if not isinstance(req, dict) or not isinstance(req.get("method"), str):
        raise RpcFault(RpcCode.INVALID_REQUEST, "Không phải JSON-RPC 2.0")
    params = req.get("params") or {}
    if not isinstance(params, dict):
        raise RpcFault(RpcCode.INVALID_PARAMS, "params phải là object")
    return req.get("id"), str(req["method"]), params


async def log_request(request: Request, call_next: Any, event: str, level: str) -> Any:
    """Middleware: request_id (giữ X-Request-ID của bên gọi) cho mọi dòng log của
    request, ghi một dòng `event` (lỗi 4xx/5xx: warning, còn lại: `level`)."""
    request_id = request.headers.get("x-request-id") or uuid.uuid4().hex[:12]
    request.state.request_id = request_id
    with LogManager.bind_context(request_id=request_id):
        t0 = time.perf_counter()
        response = await call_next(request)
        getattr(log, "warning" if response.status_code >= 400 else level)(
            event,
            "",
            method=request.method,
            path=request.url.path,
            status=response.status_code,
            duration_ms=round((time.perf_counter() - t0) * 1000, 1),
        )
        response.headers["X-Request-ID"] = request_id
        return response


def rpc_ok(rid: Any, result: dict[str, Any]) -> JSONResponse:
    """Response JSON-RPC thành công."""
    return JSONResponse({"jsonrpc": "2.0", "id": rid, "result": result})


def rpc_error(rid: Any, code: int, message: str, status: int = 200) -> JSONResponse:
    """Response JSON-RPC lỗi (mã HTTP theo hợp đồng: 200, riêng 401 / 413)."""
    return JSONResponse(
        {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}},
        status_code=status,
    )


class A2AServer:
    """App FastAPI JSON-RPC quanh một A2ACore."""

    def __init__(
        self,
        settings: ServerSettings,
        core: A2ACore,
        health: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        """health(): trường thêm cho /health (version, digest, deployment_id...)."""
        self.settings = settings
        self.core = core
        self.health_info = health or dict
        self.card = core.card.render(f"{settings.public_url}/a2a")

    def get_card(self) -> dict[str, Any]:
        """A1: Agent Card."""
        return self.card

    def health(self) -> dict[str, Any]:
        """A0: còn sống, kèm số task và thông tin bản đang chạy."""
        return {
            "status": "UP",
            "agentCode": self.core.card.code,
            "agentVersion": self.core.card.version,
            "tasks": self.core.registry.stats(),
            **self.health_info(),
        }

    async def a2a(self, request: Request) -> JSONResponse:
        """A2–A4: xác thực, giới hạn thân, parse JSON-RPC, gọi lõi."""
        rid: Any = None
        try:
            if not self.settings.accepts(request.headers.get(API_KEY_HEADER, "")):
                raise RpcFault(RpcCode.TASK_NOT_FOUND, "X-API-Key sai hoặc thiếu", 401)
            rid, method, params = self.parse(await request.body())
            return rpc_ok(rid, self.core.dispatch(method, params))
        except RpcFault as f:
            return rpc_error(rid, f.code, f.message, f.http_status)

    def parse(self, raw: bytes) -> tuple[Any, str, dict[str, Any]]:
        """Thân request -> (id, method, params); sai khuôn -> RpcFault."""
        return parse_rpc(raw, self.core.card.max_request_bytes)

    @staticmethod
    async def request_log(request: Request, call_next: Any) -> Any:
        """Gắn request_id vào log của request (log_request; thành công: debug)."""
        return await log_request(request, call_next, "http.request", "debug")

    def build(
        self,
        title: str | None = None,
        lifespan: Callable[[FastAPI], AbstractAsyncContextManager[None]] | None = None,
    ) -> FastAPI:
        """Lắp app: A0, A1, A2–A4; không có /docs, /openapi.json."""
        app = FastAPI(
            title=title or self.core.card.code,
            docs_url=None,
            redoc_url=None,
            openapi_url=None,
            lifespan=lifespan,
        )
        app.state.a2a = self
        app.middleware("http")(self.request_log)
        app.add_api_route(
            "/.well-known/agent-card.json", self.get_card, methods=["GET"]
        )
        app.add_api_route("/health", self.health, methods=["GET"])
        app.add_api_route("/a2a", self.a2a, methods=["POST"])
        return app


def create_app(
    settings: ServerSettings,
    core: A2ACore,
    health: Callable[[], dict[str, Any]] | None = None,
    extra_keys: Sequence[str] = (),
) -> FastAPI:
    """App JSON-RPC của một deployment; extra_keys: khoá nhận thêm (xoay khoá)."""
    if extra_keys:
        settings = ServerSettings(
            settings.public_url, (*settings.api_keys, *extra_keys)
        )
    return A2AServer(settings, core, health).build()
