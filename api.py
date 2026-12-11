"""API phục vụ skill đang mang alias @prod trên MLflow Skill Registry.

Hai chế độ chạy:
- một tiến trình (`pipeline.py serve`): đi theo alias @prod, đổi bản bằng POST /admin/reload;
- sau gateway (`pipeline.py deploy` dựng): ghim một version (SKILL_VERSION), gửi heartbeat vào Redis
  (DEPLOYMENT_ID); đổi bản bằng cách dựng tiến trình mới, không reload tại chỗ.
"""

import asyncio
import time
import uuid
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel

from skillops.config import Settings
from skillops.service import SkillService
from skillops.utils import bind_context, get_logger, setup_logging

setup_logging(Settings().log_level, Settings().log_format)
log = get_logger("api")


HEARTBEAT_EVERY_S = 5


async def heartbeat(deploy_id: str) -> None:
    """Báo "còn sống" vào Redis (key tự hết hạn). Redis lỗi chỉ ghi WARNING, API vẫn phục vụ bình thường."""
    from skillops.state import StateStore

    failing = False
    while True:
        try:
            await asyncio.to_thread(StateStore().heartbeat, deploy_id)
            if failing:
                log.info("api.heartbeat.recovered", "Gửi heartbeat lại được", deploy_id=deploy_id)
            failing = False
        except Exception as e:  # pylint: disable=broad-exception-caught
            if not failing:  # chỉ ghi lần đầu của một chuỗi lỗi
                log.warning("api.heartbeat.failed", "Không gửi được heartbeat vào Redis", error=str(e))
            failing = True
        await asyncio.sleep(HEARTBEAT_EVERY_S)


@asynccontextmanager
async def lifespan(_: FastAPI):
    log.info("api.startup", "API khởi động", **Settings().as_log_fields())
    SkillService().reload()
    deploy_id = Settings().deployment_id
    task = asyncio.create_task(heartbeat(deploy_id)) if deploy_id else None
    yield
    if task:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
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
    if (pinned := SkillService().pinned_version) is not None:
        raise HTTPException(
            409, f"Tiến trình ghim version {pinned}: đổi bản bằng `python pipeline.py deploy`, không reload tại chỗ"
        )
    SkillService().reload()
    return SkillService().info()
