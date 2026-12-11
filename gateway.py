"""Gateway: điểm vào cố định cho client, chuyển request tới API đang phục vụ theo routing trong Redis.

    client ──► gateway :8000 ──► stable (API ghim version cũ/hiện tại)
                             └─► canary (API bản mới, nhận canary_weight % request) khi đang rollout canary

Đổi routing trong Redis (do `pipeline.py deploy`) là đổi traffic ngay ở request kế tiếp, không cần khởi động lại gì.
Gateway đếm request đang chạy (để drain bản cũ trước khi tắt) và số lỗi theo từng bản (để đánh giá canary).
"""

import random
import time
import uuid
from contextlib import asynccontextmanager

import httpx
import redis
from fastapi import FastAPI, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from skillops.config import Settings
from skillops.state import Routing, StateStore, Upstream
from skillops.utils import bind_context, get_logger, setup_logging

setup_logging(Settings().log_level, Settings().log_format)
log = get_logger("gateway")

# header chỉ có nghĩa trên một chặng kết nối, không chuyển tiếp
HOP_BY_HOP = {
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
METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"]


class Gateway:
    """Chọn upstream và chuyển tiếp. Redis lỗi thì dùng routing đọc được lần cuối, bộ đếm bỏ qua."""

    def __init__(self, state: StateStore | None = None, http: httpx.Client | None = None, rand=random.random):
        self.state = state or StateStore()
        self.http = http or httpx.Client(timeout=httpx.Timeout(120, connect=2))
        self.rand = rand
        self._last_routing: Routing | None = None

    def routing(self) -> Routing | None:
        try:
            self._last_routing = self.state.get_routing()
        except redis.RedisError as e:
            log.warning("gateway.redis.failed", "Không đọc được routing, dùng bản đọc lần cuối", error=str(e))
        return self._last_routing

    def pick(self, routing: Routing) -> Upstream | None:
        if routing.canary and routing.canary_weight > 0 and self.rand() * 100 < routing.canary_weight:
            return routing.canary
        return routing.stable or routing.canary

    def _count(self, fn, *args) -> None:
        try:
            fn(*args)
        except redis.RedisError:
            pass  # bộ đếm chỉ phục vụ drain/canary; không để Redis lỗi làm hỏng request của người dùng

    def forward(self, method: str, path: str, query: str, headers: dict[str, str], body: bytes) -> Response:
        routing = self.routing()
        target = self.pick(routing) if routing else None
        if target is None:
            return JSONResponse(
                {"detail": "Chưa có bản API nào đang phục vụ: chạy `python pipeline.py deploy`"}, status_code=503
            )
        fwd = {k: v for k, v in headers.items() if k.lower() not in HOP_BY_HOP}
        tried: set[str] = set()
        while True:
            up = target
            tried.add(up.deploy_id)
            self._count(self.state.incr_inflight, up.deploy_id)
            try:
                r = self.http.request(method, f"{up.url}/{path}", params=query or None, headers=fwd, content=body)
            except httpx.ConnectError as e:
                # Chưa gửi được request nên thử lại an toàn: bản canary chết, hoặc bản cũ vừa tắt ngay sau khi
                # routing đổi. Thử lại sang bản stable mới nhất, mỗi bản tối đa một lần.
                self._count(self.state.record_result, up.deploy_id, False)
                fresh = self.routing()
                fallback = fresh.stable if fresh and fresh.stable and fresh.stable.deploy_id not in tried else None
                log.warning(
                    "gateway.upstream.failed",
                    "Không kết nối được API",
                    deploy_id=up.deploy_id,
                    error=type(e).__name__,
                    retry_to=fallback.deploy_id if fallback else None,
                )
                if fallback:
                    target = fallback
                    continue
                return JSONResponse({"detail": "API phía sau không phản hồi"}, status_code=502)
            except httpx.TransportError as e:
                self._count(self.state.record_result, up.deploy_id, False)
                log.warning("gateway.upstream.failed", "Lỗi khi chờ API", deploy_id=up.deploy_id, error=str(e))
                return JSONResponse({"detail": "API phía sau lỗi khi xử lý"}, status_code=502)
            finally:
                self._count(self.state.decr_inflight, up.deploy_id)
            self._count(self.state.record_result, up.deploy_id, r.status_code < 500)
            out = {k: v for k, v in r.headers.items() if k.lower() not in HOP_BY_HOP}
            out["X-Upstream-Deployment"] = up.deploy_id
            if up.version is not None:
                out["X-Upstream-Version"] = str(up.version)
            return Response(content=r.content, status_code=r.status_code, headers=out)


_gateway: Gateway | None = None  # pylint: disable=invalid-name  # tạo trễ, test thay được


def get_gateway() -> Gateway:
    global _gateway  # pylint: disable=global-statement
    if _gateway is None:
        _gateway = Gateway()
    return _gateway


@asynccontextmanager
async def lifespan(_: FastAPI):
    s = Settings()
    log.info("gateway.startup", "Gateway khởi động", redis_url=s.redis_url, skill=s.skill_name)
    yield
    log.info("gateway.shutdown", "Gateway dừng")


app = FastAPI(title="Gateway: phân loại văn bản", lifespan=lifespan)


@app.middleware("http")
async def request_log(request: Request, call_next):
    """Mỗi request một request_id (giữ nguyên nếu client gửi X-Request-ID), chuyển tiếp xuống API phía sau."""
    request_id = request.headers.get("x-request-id") or uuid.uuid4().hex[:12]
    request.state.request_id = request_id
    with bind_context(request_id=request_id):
        t0 = time.perf_counter()
        response = await call_next(request)
        getattr(log, "warning" if response.status_code >= 400 else "info")(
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


@app.get("/gateway/health")
def gateway_health():
    routing = get_gateway().routing()
    return {"ok": True, "routing": routing.as_dict() if routing else None}


@app.get("/gateway/status")
def gateway_status():
    from skillops.deployer import Deployer

    return Deployer().status()


@app.api_route("/{path:path}", methods=METHODS)
async def proxy(path: str, request: Request):
    body = await request.body()
    headers = dict(request.headers) | {"x-request-id": request.state.request_id}
    return await run_in_threadpool(
        get_gateway().forward, request.method, path, request.url.query, headers, body
    )  # httpx/redis đồng bộ: chạy trong threadpool để không chặn event loop
