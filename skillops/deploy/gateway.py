"""Gateway: điểm vào cố định cho client, chuyển request theo routing trong Redis.

    client ──► gateway :8000 ──► stable (API ghim version hiện tại)
                             └─► canary (API bản mới, canary_weight % request)

Đổi routing trong Redis (do `skillops deploy`) là đổi traffic ngay ở request kế
tiếp, không cần khởi động lại. Gateway đếm request đang chạy (để drain bản cũ trước
khi tắt) và số lỗi theo từng bản (để đánh giá canary).

    skillops --config skillops.yaml gateway
"""

# Không dùng `from __future__ import annotations`: FastAPI cần annotation thật.

import random
import time
import uuid
from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import httpx
import redis
from fastapi import FastAPI, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from skillops.config import SkillOpsConfig
from skillops.deploy.state import Routing, StateStore, Upstream
from skillops.utils import ConfigSingleton, LogManager

log = LogManager().get_logger(__name__)

# header chỉ có nghĩa trên một chặng kết nối, không chuyển tiếp
HOP_BY_HOP = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailers",
        "transfer-encoding",
        "upgrade",
        "host",
        "content-length",
        "content-encoding",
    }
)
METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"]


@dataclass(frozen=True)
class ProxyRequest:
    """Request của client cần chuyển tiếp."""

    method: str
    path: str
    query: str
    headers: dict[str, str]
    body: bytes


class Gateway(metaclass=ConfigSingleton):
    """Singleton: chọn upstream và chuyển tiếp.

    Redis lỗi thì dùng routing đọc được lần cuối, bộ đếm bỏ qua. state, http,
    rand: truyền bản giả khi test.
    """

    def __init__(
        self,
        cfg: SkillOpsConfig,
        state: StateStore | None = None,
        http: httpx.Client | None = None,
        rand: Callable[[], float] = random.random,
    ) -> None:
        """Mặc định: StateStore(cfg), httpx.Client chờ tối đa 120s."""
        self.cfg = cfg
        self.state = state or StateStore(cfg)
        self.http = http or httpx.Client(timeout=httpx.Timeout(120, connect=2))
        self.rand = rand
        self._last_routing: Routing | None = None

    def routing(self) -> Routing | None:
        """Routing hiện tại; Redis lỗi thì bản đọc được lần cuối."""
        try:
            self._last_routing = self.state.get_routing()
        except redis.RedisError as e:
            log.warning(
                "gateway.redis.failed",
                "Không đọc được routing, dùng bản đọc lần cuối",
                error=str(e),
            )
        return self._last_routing

    def pick(self, routing: Routing) -> Upstream | None:
        """canary với xác suất canary_weight %, còn lại stable."""
        weight = routing.canary_weight
        if routing.canary and weight > 0 and self.rand() * 100 < weight:
            return routing.canary
        return routing.stable or routing.canary

    def _count(self, fn: Callable[..., None], *args: Any) -> None:
        """Gọi bộ đếm; Redis lỗi không được làm hỏng request của người dùng."""
        try:
            fn(*args)
        except redis.RedisError:
            log.debug("gateway.counter.skipped", "Redis lỗi, bỏ qua bộ đếm")

    def forward(self, req: ProxyRequest) -> Response:
        """Chuyển request tới bản được chọn; không kết nối được thì thử bản stable."""
        routing = self.routing()
        target = self.pick(routing) if routing else None
        if target is None:
            return JSONResponse(
                {"detail": "Chưa có bản API nào đang phục vụ: chạy `skillops deploy`"},
                status_code=503,
            )
        tried: set[str] = set()
        while True:
            tried.add(target.deploy_id)
            response = self._send(target, req)
            if response is not None:
                return response
            # chưa gửi được request nên thử lại an toàn: bản canary chết, hoặc bản
            # cũ vừa tắt ngay sau khi routing đổi; mỗi bản tối đa một lần
            fresh = self.routing()
            fallback = fresh.stable if fresh else None
            log.warning(
                "gateway.upstream.failed",
                "Không kết nối được API",
                deploy_id=target.deploy_id,
                retry_to=fallback.deploy_id if fallback else None,
            )
            if fallback is None or fallback.deploy_id in tried:
                return JSONResponse(
                    {"detail": "API phía sau không phản hồi"}, status_code=502
                )
            target = fallback

    def _send(self, up: Upstream, req: ProxyRequest) -> Response | None:
        """Gửi tới một bản; None nếu không kết nối được (được phép thử bản khác)."""
        traffic = self.state.traffic
        headers = {k: v for k, v in req.headers.items() if k.lower() not in HOP_BY_HOP}
        self._count(traffic.incr_inflight, up.deploy_id)
        try:
            r = self.http.request(
                req.method,
                f"{up.url}/{req.path}",
                params=req.query or None,
                headers=headers,
                content=req.body,
            )
        except httpx.ConnectError:
            self._count(traffic.record_result, up.deploy_id, False)
            return None
        except httpx.TransportError as e:
            self._count(traffic.record_result, up.deploy_id, False)
            log.warning(
                "gateway.upstream.failed",
                "Lỗi khi chờ API",
                deploy_id=up.deploy_id,
                error=str(e),
            )
            return JSONResponse(
                {"detail": "API phía sau lỗi khi xử lý"}, status_code=502
            )
        finally:
            self._count(traffic.decr_inflight, up.deploy_id)
        self._count(traffic.record_result, up.deploy_id, r.status_code < 500)
        out = {k: v for k, v in r.headers.items() if k.lower() not in HOP_BY_HOP}
        out["X-Upstream-Deployment"] = up.deploy_id
        if up.version is not None:
            out["X-Upstream-Version"] = str(up.version)
        return Response(content=r.content, status_code=r.status_code, headers=out)


class GatewayApp(metaclass=ConfigSingleton):
    """Singleton: dựng app FastAPI của gateway (route /gateway/* + proxy)."""

    def __init__(self, cfg: SkillOpsConfig, gateway: Gateway | None = None) -> None:
        """gateway bỏ trống: Gateway(cfg)."""
        self.cfg = cfg
        self.gateway = gateway or Gateway(cfg)

    @asynccontextmanager
    async def _lifespan(self, _: FastAPI):
        """Log khởi động / dừng."""
        log.info(
            "gateway.startup",
            "Gateway khởi động",
            redis_url=self.cfg.deploy.redis_url,
            skill=self.cfg.skill.name,
        )
        yield
        log.info("gateway.shutdown", "Gateway dừng")

    async def _request_log(self, request: Request, call_next):
        """request_id cho mỗi request (giữ X-Request-ID của client), log kết quả."""
        request_id = request.headers.get("x-request-id") or uuid.uuid4().hex[:12]
        request.state.request_id = request_id
        with LogManager.bind_context(request_id=request_id):
            t0 = time.perf_counter()
            response = await call_next(request)
            level = "warning" if response.status_code >= 400 else "info"
            getattr(log, level)(
                "gateway.request",
                "",
                method=request.method,
                path=request.url.path,
                status=response.status_code,
                upstream=response.headers.get("x-upstream-deployment"),
                duration_ms=round((time.perf_counter() - t0) * 1000, 1),
            )
            response.headers["X-Request-ID"] = request_id
            return response

    def _health(self) -> dict[str, Any]:
        """GET /gateway/health: gateway sống và routing đang dùng."""
        routing = self.gateway.routing()
        return {"ok": True, "routing": routing.as_dict() if routing else None}

    def _status(self) -> dict[str, Any]:
        """GET /gateway/status: như `skillops status`."""
        from skillops.deploy.deployer import Deployer

        return Deployer(self.cfg).status()

    async def _proxy(self, path: str, request: Request) -> Response:
        """Mọi route khác: chuyển tiếp xuống API phía sau."""
        headers = dict(request.headers) | {"x-request-id": request.state.request_id}
        req = ProxyRequest(
            request.method, path, request.url.query, headers, await request.body()
        )
        # httpx / redis đồng bộ: chạy trong threadpool để không chặn event loop
        return await run_in_threadpool(self.gateway.forward, req)

    def build(self) -> FastAPI:
        """Lắp app gateway."""
        app = FastAPI(
            title=f"SkillOps Gateway: {self.cfg.skill.name}", lifespan=self._lifespan
        )
        app.middleware("http")(self._request_log)
        app.add_api_route("/gateway/health", self._health, methods=["GET"])
        app.add_api_route("/gateway/status", self._status, methods=["GET"])
        app.add_api_route("/{path:path}", self._proxy, methods=METHODS)
        return app
