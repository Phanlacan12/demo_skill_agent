"""API phục vụ skill đang mang alias: base nằm trong skillops, user mở rộng qua hook.

Phần base (luôn có, không ghi đè được):
- lifespan: nạp bản skill đang mang alias khi khởi động (SkillService, kiểm digest);
- middleware: request_id (header X-Request-ID) gắn vào mọi dòng log, log
  `http.request`;
- route: GET /health, POST /admin/reload, POST {invoke_path} (mặc định /v1/invoke).

Tùy biến bằng cách kế thừa SkillAPI và chỉ dùng các hook: `title`, `invoke_path`,
`request_model`, `response_model`, `to_input()`, `to_response()`, `extra_routes()`,
`on_startup()`, `on_shutdown()`.

    class ClassifyAPI(SkillAPI):
        invoke_path = "/v1/classify"

        def to_response(self, result):
            return {"don_vi": (result["output"] or {}).get("don_vi")}

Khai báo trong config `api: {class: "classify_api:ClassifyAPI"}` rồi chạy bằng lệnh
của skillops (deploy bằng uvicorn thì config lấy từ SKILLOPS_CONFIG):

    skillops --config skillops.yaml serve
    uvicorn skillops.api:SkillAPIFactory.factory --factory
"""

# Không dùng `from __future__ import annotations`: FastAPI cần annotation thật
# để đọc body.

import inspect
import time
import uuid
from contextlib import asynccontextmanager
from typing import Any, ClassVar, cast, final

from fastapi import APIRouter, FastAPI, Request
from fastapi.routing import APIRoute
from pydantic import BaseModel

from skillops.config import ConfigLoader, SkillOpsConfig
from skillops.service import SkillService
from skillops.utils import ConfigSingleton, LogManager, ObjectImporter, Singleton

log = LogManager().get_logger(__name__)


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
    # None: tự tạo model có một trường chuỗi tên `eval.input_field` (mặc định text)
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

    def __init__(self, cfg: SkillOpsConfig, service: SkillService | None = None):
        """service bỏ trống: SkillService(cfg) (singleton)."""
        self.cfg = cfg
        self.service = service if service is not None else SkillService(cfg)

    # ---------- hook cho user ----------
    def to_input(self, req: BaseModel) -> str:
        """Body của request -> văn bản cho agent; mặc định trường eval.input_field."""
        return str(getattr(req, self.cfg.eval.input_field))

    def to_response(self, result: dict[str, Any]) -> Any:
        """Kết quả SkillService.invoke -> body trả về (khớp response_model nếu có)."""
        return result

    def extra_routes(self, router: APIRouter) -> None:
        """Thêm route riêng vào router; không được trùng route base."""

    def on_startup(self) -> None:
        """Chạy sau khi đã nạp skill lúc khởi động."""

    def on_shutdown(self) -> None:
        """Chạy khi API dừng."""

    # ---------- phần base ----------
    def _build_request_model(self) -> type[BaseModel]:
        """request_model của lớp; bỏ trống thì model một trường eval.input_field."""
        field = self.cfg.eval.input_field
        if self.request_model is None:
            namespace = {"__annotations__": {field: str}, "__module__": __name__}
            return cast(type[BaseModel], type("InvokeRequest", (BaseModel,), namespace))
        uses_default_input = type(self).to_input is SkillAPI.to_input
        if uses_default_input and field not in self.request_model.model_fields:
            raise ValueError(
                f"{type(self).__name__}.request_model thiếu trường {field!r} "
                "(eval.input_field); thêm trường đó hoặc cài to_input()"
            )
        return self.request_model

    @asynccontextmanager
    async def _lifespan(self, _: FastAPI):
        """Nạp skill khi khởi động, gọi hook on_startup / on_shutdown."""
        api = type(self).__name__
        log.info("api.startup", "API khởi động", api=api, **self.cfg.as_log_fields())
        self.service.reload()
        self.on_startup()
        yield
        self.on_shutdown()
        log.info("api.shutdown", "API dừng")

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
        """POST /admin/reload: nạp lại bản đang mang alias."""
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
    """Singleton: nơi duy nhất dựng app API từ config (lớp trong api.class)."""

    def load_class(self, cfg: SkillOpsConfig) -> type[SkillAPI]:
        """Lớp API trong `api.class` (bỏ trống: SkillAPI); phải kế thừa SkillAPI."""
        if not cfg.api.cls:
            return SkillAPI
        cls = ObjectImporter().load(cfg.api.cls, cfg.root)
        if not (isinstance(cls, type) and issubclass(cls, SkillAPI)):
            raise TypeError(
                f"api.class={cfg.api.cls!r} phải là lớp kế thừa skillops.api.SkillAPI"
            )
        return cls

    def create_app(self, cfg: SkillOpsConfig | None = None) -> FastAPI:
        """Cấu hình log, nạp lớp API, build. cfg bỏ trống: đọc SKILLOPS_CONFIG."""
        cfg = cfg or ConfigLoader().load()
        LogManager().setup(cfg.log.level, cfg.log.format)
        return self.load_class(cfg)(cfg).build()

    def describe(self, cfg: SkillOpsConfig) -> dict[str, Any]:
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
