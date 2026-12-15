"""Gateway của một project: mặt tiền A2A của mọi agent trong project.

    BE ──► gateway :8000 /<skill>/<agentVersion>/{agent card, health, a2a}
                │   (skillops.deploy.facade.AgentFacade: một agent trong mắt BE)
                ├─► stable của nhóm <skill>@<agentVersion>   (task mới)
                ├─► canary của nhóm (canary_weight % task mới)
                └─► bản đang giữ task (GetTask / CancelTask / gửi lặp messageId)

Danh sách nhóm và routing đọc từ Redis ở mỗi request, nên deploy thêm agent hay đổi
bản không cần khởi động lại gateway. Redis lỗi thì dùng bản đọc lần cuối. Route của
chính gateway: GET /gateway/health, GET /gateway/status.

    skillops --project van-thu.yaml gateway
"""

# Không dùng `from __future__ import annotations`: FastAPI cần annotation thật.

import random
from collections.abc import Callable
from contextlib import asynccontextmanager
from typing import Any

import httpx
import redis
from fastapi import FastAPI, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from skillops.a2a.server import log_request
from skillops.deploy.facade import AgentFacade
from skillops.deploy.project import ProjectConfig
from skillops.deploy.state import Routing, StateStore, Upstream
from skillops.utils import ConfigSingleton, LogManager

log = LogManager().get_logger(__name__)

METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"]


class Gateway(metaclass=ConfigSingleton):
    """Singleton: nhóm định tuyến, routing, chọn bản cho task mới, bộ đếm.

    Redis lỗi thì dùng danh sách nhóm và routing đọc được lần cuối, bộ đếm bỏ qua.
    state, http, rand: truyền bản giả khi test.
    """

    def __init__(
        self,
        cfg: ProjectConfig,
        state: StateStore | None = None,
        http: httpx.Client | None = None,
        rand: Callable[[], float] = random.random,
    ) -> None:
        """Mặc định: StateStore(cfg), httpx.Client chờ tối đa request_timeout_s."""
        self.cfg = cfg
        self.state = state or StateStore(cfg)
        timeout = httpx.Timeout(cfg.rollout.request_timeout_s, connect=2)
        self.http = http or httpx.Client(timeout=timeout)
        self.rand = rand
        self._last_skills: list[str] = []
        self._last_routing: dict[str, Routing] = {}
        self.facade = AgentFacade(cfg, self.state, self, self.http)

    def skills(self) -> list[str]:
        """Các nhóm `<skill>@<agentVersion>` đã deploy; Redis lỗi: bản đọc lần cuối."""
        try:
            self._last_skills = list(self.state.skills())
        except redis.RedisError as e:
            log.warning(
                "gateway.redis.failed",
                "Không đọc được danh sách agent, dùng bản đọc lần cuối",
                error=str(e),
            )
        return self._last_skills

    def routing(self, group: str) -> Routing | None:
        """Routing hiện tại của một nhóm; Redis lỗi thì bản đọc được lần cuối."""
        try:
            self._last_routing[group] = self.state.skill(group).get_routing()
        except redis.RedisError as e:
            log.warning(
                "gateway.redis.failed",
                "Không đọc được routing, dùng bản đọc lần cuối",
                group=group,
                error=str(e),
            )
        return self._last_routing.get(group)

    def pick(self, routing: Routing) -> Upstream | None:
        """Bản nhận task mới: canary với xác suất canary_weight %, còn lại stable."""
        weight = routing.canary_weight
        if routing.canary and weight > 0 and self.rand() * 100 < weight:
            return routing.canary
        return routing.stable or routing.canary

    @staticmethod
    def count(fn: Callable[..., None], *args: Any) -> None:
        """Gọi bộ đếm; Redis lỗi không được làm hỏng request của BE."""
        try:
            fn(*args)
        except redis.RedisError:
            log.debug("gateway.counter.skipped", "Redis lỗi, bỏ qua bộ đếm")


class GatewayApp(metaclass=ConfigSingleton):
    """Singleton: dựng app FastAPI của gateway (route /gateway/* + mặt tiền agent)."""

    def __init__(self, cfg: ProjectConfig, gateway: Gateway | None = None) -> None:
        """gateway bỏ trống: Gateway(cfg)."""
        self.cfg = cfg
        self.gateway = gateway or Gateway(cfg)

    @asynccontextmanager
    async def _lifespan(self, _: FastAPI):
        """Log khởi động / dừng."""
        log.info(
            "gateway.startup",
            "Gateway khởi động",
            project=self.cfg.project,
            public_url=self.cfg.public_url,
            agents=self.gateway.skills(),
        )
        yield
        log.info("gateway.shutdown", "Gateway dừng")

    @staticmethod
    async def _request_log(request: Request, call_next):
        """request_id cho mỗi request (giữ X-Request-ID của BE), log kết quả."""
        return await log_request(request, call_next, "gateway.request", "info")

    def _health(self) -> dict[str, Any]:
        """GET /gateway/health: gateway sống và routing của từng agent."""
        agents = {}
        for group in self.gateway.skills():
            routing = self.gateway.routing(group)
            agents[group] = routing.as_dict() if routing else None
        return {"ok": True, "project": self.cfg.project, "agents": agents}

    def _status(self) -> dict[str, Any]:
        """GET /gateway/status: như `skillops status`."""
        from skillops.deploy.deployer import Deployer

        return Deployer(self.cfg).status()

    async def _agent(self, path: str, request: Request) -> Response:
        """Mọi route khác: mặt tiền của một agent (AgentFacade)."""
        facade = self.gateway.facade
        target = facade.target(path)
        if target is None:
            return JSONResponse(
                {
                    "detail": f"Không có agent ở /{path} trong project "
                    f"{self.cfg.project!r}",
                    "agents": self.gateway.skills(),
                },
                status_code=404,
            )
        headers = dict(request.headers) | {"x-request-id": request.state.request_id}
        body = await request.body()
        # httpx / redis đồng bộ: chạy trong threadpool để không chặn event loop
        reply = await run_in_threadpool(
            facade.handle, request.method, target, headers, body
        )
        return JSONResponse(reply.body, status_code=reply.status)

    def build(self) -> FastAPI:
        """Lắp app gateway."""
        app = FastAPI(
            title=f"SkillOps Gateway: {self.cfg.project}",
            lifespan=self._lifespan,
            docs_url=None,
            redoc_url=None,
            openapi_url=None,
        )
        app.middleware("http")(self._request_log)
        app.add_api_route("/gateway/health", self._health, methods=["GET"])
        app.add_api_route("/gateway/status", self._status, methods=["GET"])
        app.add_api_route("/{path:path}", self._agent, methods=METHODS)
        return app
