"""API phục vụ skill đang mang alias: base nằm trong skillops, user mở rộng qua hook.

Phần base (luôn có, không ghi đè được):
- lifespan: nạp bản skill đang mang alias khi khởi động (SkillService, kiểm digest);
- middleware: request_id (header X-Request-ID) gắn vào mọi dòng log, log
  `http.request`;
- route: GET /health, POST /admin/reload, POST {invoke_path} (mặc định /v1/invoke);
- tiến trình do `skillops deploy` dựng (ghim version): gửi heartbeat vào Redis của
  project, /admin/reload trả 409 (đổi bản bằng deploy, không reload tại chỗ).

Tùy biến bằng cách kế thừa SkillAPI và chỉ dùng các hook: `title`, `invoke_path`,
`request_model`, `response_model`, `to_input()`, `to_response()`, `extra_routes()`,
`on_startup()`, `on_shutdown()`, `smoke_request()` (body smoke test khi deploy).

    class ClassifyAPI(SkillAPI):
        invoke_path = "/v1/classify"

        def to_response(self, result):
            return {"don_vi": (result["output"] or {}).get("don_vi")}

Lớp API do người deploy viết và khai báo trong file project, theo từng skill:
`skills: {<tên>: {api: {class: "classify_api:ClassifyAPI"}}}`. Chạy bằng lệnh của
skillops:

    skillops --project van-thu.yaml serve --skill phan-loai-van-ban   # người deploy
    skillops --config skillops.yaml serve          # người viết skill thử, API gốc
    uvicorn skillops.api:SkillAPIFactory.factory --factory
      (SKILLOPS_PROJECT + SKILLOPS_SKILL, hoặc SKILLOPS_CONFIG)
"""

# Không dùng `from __future__ import annotations`: FastAPI cần annotation thật
# để đọc body.

import asyncio
import inspect
import json
import os
import time
import uuid
from contextlib import asynccontextmanager, suppress
from typing import Any, ClassVar, cast, final

from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.routing import APIRoute
from pydantic import BaseModel

from skillops.config import ConfigLoader, ServeConfig
from skillops.service import SkillService
from skillops.utils import ConfigSingleton, LogManager, ObjectImporter, Singleton

log = LogManager().get_logger(__name__)

HEARTBEAT_EVERY_S = 5


class InvokeResponse(BaseModel):
    """Response mặc định của route gọi skill."""

    output: dict[str, Any] | None
    raw: str
    valid_json: bool
    skill_version: int


class SkillAPI(metaclass=ConfigSingleton):
    """Base API của skillops, singleton theo từng lớp: một config, một skill."""

    title: ClassVar[str] = "SkillOps API"
    invoke_path: ClassVar[str] = "/v1/invoke"
    # None: tự tạo model có một trường chuỗi tên `api.input_field` (mặc định text)
    request_model: ClassVar[type[BaseModel] | None] = None
    # None: không kiểm/lọc response
    response_model: ClassVar[type[BaseModel] | None] = InvokeResponse

    BASE_PATHS: ClassVar[tuple[str, ...]] = ("/health", "/admin/reload")
    FINAL: ClassVar[tuple[str, ...]] = (
        "build",
        "_lifespan",
        "_request_log",
        "_health",
        "_reload",
        "_heartbeat",
        "_base_routes",
        "_build_request_model",
    )

    def __init_subclass__(cls, **kwargs: Any) -> None:
        """Chặn lớp con ghi đè phần base (FINAL): chỉ được dùng hook."""
        super().__init_subclass__(**kwargs)
        if overridden := [name for name in SkillAPI.FINAL if name in cls.__dict__]:
            raise TypeError(
                f"{cls.__name__} không được ghi đè phần base của SkillAPI: "
                f"{overridden}; "
                "dùng các hook"
            )

    def __init__(self, cfg: ServeConfig, service: SkillService | None = None):
        """service bỏ trống: SkillService(cfg) (singleton)."""
        self.cfg = cfg
        self.service = service if service is not None else SkillService(cfg)

    # ---------- hook cho user ----------
    def to_input(self, req: BaseModel) -> str:
        """Body của request -> văn bản cho agent; mặc định trường api.input_field.

        api.input_field nhiều trường: JSON object {trường: giá trị}, đúng dạng agent
        nhận khi eval với goldset nhiều cột (GoldsetLoader.compose_input).
        """
        from skillops.evaluation.dataset import GoldsetLoader

        field = self.cfg.api.input_field
        if isinstance(field, str):
            return str(getattr(req, field))
        return GoldsetLoader.compose_input(req.model_dump(), field)

    def to_response(self, result: dict[str, Any]) -> Any:
        """Kết quả SkillService.invoke -> body trả về (khớp response_model nếu có)."""
        return result

    def extra_routes(self, router: APIRouter) -> None:
        """Thêm route riêng vào router; không được trùng route base."""

    def on_startup(self) -> None:
        """Chạy sau khi đã nạp skill lúc khởi động."""

    def on_shutdown(self) -> None:
        """Chạy khi API dừng."""

    @classmethod
    def smoke_request(cls, cfg: ServeConfig, text: str) -> dict[str, Any]:
        """Body gửi tới invoke_path khi `skillops deploy` smoke test bản mới.

        Mặc định {api.input_field: text}; ghi đè khi request_model khác.
        api.input_field nhiều trường: `text` là JSON object (input của goldset nhiều
        cột) thì tách ra từng trường; câu thường thì đặt vào mọi trường.
        """
        field = cfg.api.input_field
        if isinstance(field, str):
            return {field: text}
        try:
            data = json.loads(text)
        except ValueError:
            data = None
        if isinstance(data, dict):
            return {f: data.get(f) for f in field}
        return {f: text for f in field}

    # ---------- phần base ----------
    def _build_request_model(self) -> type[BaseModel]:
        """request_model của lớp; bỏ trống thì model một trường api.input_field."""
        field = self.cfg.api.input_field
        names = [field] if isinstance(field, str) else list(field)
        if self.request_model is None:
            # một trường: chuỗi; nhiều trường: giá trị JSON bất kỳ (như cột goldset)
            kind: Any = str if isinstance(field, str) else Any
            namespace = {
                "__annotations__": {name: kind for name in names},
                "__module__": __name__,
            }
            return cast(type[BaseModel], type("InvokeRequest", (BaseModel,), namespace))
        uses_default_input = type(self).to_input is SkillAPI.to_input
        missing = [n for n in names if n not in self.request_model.model_fields]
        if uses_default_input and missing:
            raise ValueError(
                f"{type(self).__name__}.request_model thiếu trường "
                f"{', '.join(repr(n) for n in missing)} "
                "(api.input_field); thêm trường đó hoặc cài to_input()"
            )
        return self.request_model

    @asynccontextmanager
    async def _lifespan(self, _: FastAPI):
        """Nạp skill khi khởi động, gọi hook on_startup / on_shutdown."""
        api = type(self).__name__
        runtime = self.service.runtime
        log.info(
            "api.startup",
            "API khởi động",
            api=api,
            pinned_version=runtime.pin_version,
            deployment_id=runtime.deployment_id,
            **self.cfg.as_log_fields(),
        )
        self.service.reload()
        task = None
        if runtime.heartbeat:
            task = asyncio.create_task(self._heartbeat())
        self.on_startup()
        yield
        self.on_shutdown()
        if task:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        log.info("api.shutdown", "API dừng")

    async def _heartbeat(self) -> None:
        """Báo "còn sống" vào Redis mỗi HEARTBEAT_EVERY_S giây (key tự hết hạn).

        Redis và tiền tố key lấy từ DeployRuntime (launcher đặt), không cần config
        của project. Redis lỗi chỉ ghi WARNING (lần đầu của chuỗi lỗi), API vẫn
        phục vụ.
        """
        import redis

        from skillops.deploy.state import RedisClients, SkillState

        runtime = self.service.runtime
        deploy_id = str(runtime.deployment_id)
        failing = False
        while True:
            try:
                client = RedisClients().get(str(runtime.state_url))
                state = SkillState(client, str(runtime.state_prefix))
                await asyncio.to_thread(state.traffic.heartbeat, deploy_id)
            except (redis.RedisError, OSError) as e:
                if not failing:
                    log.warning(
                        "api.heartbeat.failed",
                        "Không gửi được heartbeat vào Redis",
                        error=str(e),
                    )
                failing = True
            else:
                if failing:
                    log.info(
                        "api.heartbeat.recovered",
                        "Gửi heartbeat lại được",
                        deploy_id=deploy_id,
                    )
                failing = False
            await asyncio.sleep(HEARTBEAT_EVERY_S)

    async def _request_log(self, request: Request, call_next):
        """Gắn request_id (header X-Request-ID nếu có) vào mọi dòng log của request."""
        request_id = request.headers.get("x-request-id") or uuid.uuid4().hex[:12]
        fields = {"method": request.method, "path": request.url.path}
        with LogManager.bind_context(request_id=request_id):
            t0 = time.perf_counter()
            try:
                response = await call_next(request)
            except Exception:
                duration_ms = round((time.perf_counter() - t0) * 1000, 1)
                log.exception(
                    "http.request.failed",
                    "Request lỗi",
                    **fields,
                    duration_ms=duration_ms,
                )
                raise
            level = "warning" if response.status_code >= 400 else "info"
            getattr(log, level)(
                "http.request",
                "",
                **fields,
                status=response.status_code,
                duration_ms=round((time.perf_counter() - t0) * 1000, 1),
            )
            response.headers["X-Request-ID"] = request_id
            return response

    def _health(self) -> dict:
        """GET /health: bản đang phục vụ."""
        return self.service.info()

    def _reload(self) -> dict:
        """POST /admin/reload: nạp lại bản đang mang alias.

        Tiến trình ghim version (do deploy dựng) -> 409.
        """
        if (pinned := self.service.pinned_version) is not None:
            raise HTTPException(
                409,
                f"Tiến trình ghim version {pinned}: đổi bản bằng `skillops deploy`, "
                "không reload tại chỗ",
            )
        self.service.reload()
        return self.service.info()

    def _base_routes(self, app: FastAPI, req_model: type[BaseModel]) -> None:
        """Gắn /health, /admin/reload và route gọi skill (body kiểu req_model)."""
        api = self

        def invoke(req):
            """Route gọi skill: to_input -> SkillService.invoke -> to_response."""
            return api.to_response(api.service.invoke(api.to_input(req)))

        invoke.__annotations__ = {"req": req_model}
        app.add_api_route("/health", self._health, methods=["GET"])
        app.add_api_route("/admin/reload", self._reload, methods=["POST"])
        app.add_api_route(
            self.invoke_path,
            invoke,
            methods=["POST"],
            response_model=self.response_model,
        )

    @final
    def build(self) -> FastAPI:
        """Lắp app: base + route riêng; route riêng trùng route base -> ValueError."""
        reserved = {*self.BASE_PATHS, self.invoke_path}
        if not self.invoke_path.startswith("/") or self.invoke_path in self.BASE_PATHS:
            raise ValueError(
                f"invoke_path={self.invoke_path!r} không hợp lệ hoặc trùng route base "
                f"{self.BASE_PATHS}"
            )
        req_model = self._build_request_model()
        router = APIRouter()
        self.extra_routes(router)
        if clash := sorted({getattr(r, "path", "") for r in router.routes} & reserved):
            raise ValueError(
                f"{type(self).__name__}.extra_routes trùng route base của skillops: "
                f"{clash}"
            )
        app = FastAPI(title=self.title, lifespan=self._lifespan)
        app.state.skill_api = self
        app.state.service = self.service
        app.middleware("http")(self._request_log)
        self._base_routes(app, req_model)
        app.include_router(router)
        return app


class SkillAPIFactory(metaclass=Singleton):
    """Singleton: nơi duy nhất dựng app API từ ServeConfig (lớp trong api.cls)."""

    def load_class(self, cfg: ServeConfig) -> type[SkillAPI]:
        """Lớp API trong `api.class` (bỏ trống: SkillAPI); phải kế thừa SkillAPI."""
        if not cfg.api.cls:
            return SkillAPI
        cls = ObjectImporter().load(cfg.api.cls, cfg.root)
        if not (isinstance(cls, type) and issubclass(cls, SkillAPI)):
            raise TypeError(
                f"api.class={cfg.api.cls!r} phải là lớp kế thừa skillops.api.SkillAPI"
            )
        return cls

    def create_app(self, cfg: ServeConfig | None = None) -> FastAPI:
        """Cấu hình log, nạp lớp API, build. cfg bỏ trống: self.from_env()."""
        cfg = cfg or self.from_env()
        LogManager().setup(cfg.log.level, cfg.log.format)
        return self.load_class(cfg)(cfg).build()

    @staticmethod
    def from_env() -> ServeConfig:
        """ServeConfig theo môi trường.

        Có SKILLOPS_PROJECT và SKILLOPS_SKILL: skill trong project (người deploy).
        Không thì SKILLOPS_CONFIG (người viết skill thử, API gốc).
        """
        skill = os.getenv("SKILLOPS_SKILL")
        if skill and os.getenv("SKILLOPS_PROJECT"):
            from skillops.deploy.project import ProjectLoader

            return ProjectLoader().load().serve_config(skill)
        return ConfigLoader().load().serving()

    def describe(self, cfg: ServeConfig) -> dict[str, Any]:
        """Mô tả API dựng từ config (dựng app, không chạy server, không nạp skill).

        Gồm lớp API, lớp base, file nguồn (nếu tự viết), invoke_path, các route và
        OpenAPI đầy đủ (schema request / response).
        """
        api_cls = self.load_class(cfg)
        app = api_cls(cfg).build()
        routes = [
            {"path": r.path, "methods": sorted(r.methods or ())}
            for r in app.routes
            if isinstance(r, APIRoute)
        ]
        source = None if api_cls is SkillAPI else inspect.getsourcefile(api_cls)
        return {
            "class": f"{api_cls.__module__}:{api_cls.__qualname__}",
            "base": f"{SkillAPI.__module__}:{SkillAPI.__qualname__}",
            "source": source,
            "title": api_cls.title,
            "invoke_path": api_cls.invoke_path,
            "base_paths": list(SkillAPI.BASE_PATHS),
            "routes": sorted(routes, key=lambda r: r["path"]),
            "openapi": app.openapi(),
        }

    @classmethod
    def factory(cls) -> FastAPI:
        """Cho `uvicorn skillops.api:SkillAPIFactory.factory --factory`."""
        return cls().create_app()
