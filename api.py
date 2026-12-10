"""API phục vụ skill đang mang alias @prod trên MLflow Skill Registry."""

import time
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from pydantic import BaseModel

from skillops.config import Settings
from skillops.service import SkillService
from skillops.utils import bind_context, get_logger, setup_logging

setup_logging(Settings().log_level, Settings().log_format)
log = get_logger("api")


@asynccontextmanager
async def lifespan(_: FastAPI):
    log.info("api.startup", "API khởi động", **Settings().as_log_fields())
    SkillService().reload()
    yield
    log.info("api.shutdown", "API dừng")


app = FastAPI(title="Skill API: phân loại văn bản", lifespan=lifespan)


@app.middleware("http")
async def request_log(request: Request, call_next):
    """Mỗi request một request_id (lấy từ header X-Request-ID nếu có), gắn vào mọi dòng log của request."""
    request_id = request.headers.get("x-request-id") or uuid.uuid4().hex[:12]
    with bind_context(request_id=request_id):
        t0 = time.perf_counter()
        fields = {"method": request.method, "path": request.url.path}
        try:
            response = await call_next(request)
        except Exception:
            log.exception(
                "http.request.failed", "Request lỗi", **fields, duration_ms=round((time.perf_counter() - t0) * 1000, 1)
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


class Req(BaseModel):
    text: str


@app.get("/health")
def health():
    return SkillService().info()


@app.post("/v1/classify")
def classify(req: Req):
    out = SkillService().classify(req.text)
    return {"don_vi": out["don_vi"], "ly_do": out["ly_do"], "skill_version": out["skill_version"]}


@app.post("/admin/reload")
def reload():
    SkillService().reload()
    return SkillService().info()
