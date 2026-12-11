"""Trạng thái service/API lưu trong Redis: bản nào đang phục vụ, ở đâu, khỏe không, đang rollout gì.

Mọi key nằm dưới tiền tố `skillops:<skill_name>:` (bảng đầy đủ ở README, mục B5):

    routing            hash    bản stable/canary đang nhận traffic, tỉ lệ canary, version trước đó
    deploy:<id>        hash    một tiến trình API: version, digest, url, pid, status, thời điểm
    deploys            set     các deploy_id đã biết
    alive:<id>         string  heartbeat do chính tiến trình API ghi, tự hết hạn (TTL)
    inflight:<id>      counter số request gateway đang chuyển tới bản đó (dùng khi drain)
    req:<id>, err:<id> counter số request / số lỗi qua gateway (dùng khi đánh giá canary)
    rollout            hash    lần triển khai gần nhất: chiến lược, từ/tới version, giai đoạn, lỗi
    lock:rollout       string  khóa: mỗi lúc chỉ một lần triển khai
    events             stream  lịch sử sự kiện triển khai
"""

import os
import socket
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

import redis

from skillops.config import Settings
from skillops.utils import Singleton, get_logger

log = get_logger(__name__)

HEARTBEAT_TTL_S = 15
EVENTS_MAXLEN = 1000

# Trạng thái của một deployment (field `status` trong deploy:<id>)
STARTING, HEALTHY, CANARY, LIVE, DRAINING, STOPPED, FAILED = (
    "starting",  # tiến trình vừa bật, chưa qua health check
    "healthy",  # qua health check + smoke test, chưa nhận traffic
    "canary",  # đang nhận một phần traffic
    "live",  # bản stable, nhận toàn bộ traffic (trừ phần canary)
    "draining",  # đã rút khỏi routing, chờ request đang chạy xong
    "stopped",  # đã tắt
    "failed",  # hỏng khi triển khai, đã tắt, routing không đổi
)
ACTIVE_STATUSES = (STARTING, HEALTHY, CANARY, LIVE, DRAINING)


class RolloutLocked(RuntimeError):
    """Đang có một lần triển khai khác giữ khóa."""


@dataclass(frozen=True)
class Upstream:
    deploy_id: str
    url: str
    version: int | None


@dataclass(frozen=True)
class Routing:
    stable: Upstream | None
    canary: Upstream | None
    canary_weight: int
    previous_version: int | None
    updated_at: str | None

    @classmethod
    def from_hash(cls, h: dict[str, str]) -> "Routing":
        def upstream(role: str) -> Upstream | None:
            if not h.get(role) or not h.get(f"{role}_url"):
                return None
            v = h.get(f"{role}_version")
            return Upstream(h[role], h[f"{role}_url"], int(v) if v else None)

        prev = h.get("previous_version")
        return cls(
            stable=upstream("stable"),
            canary=upstream("canary"),
            canary_weight=int(h.get("canary_weight") or 0),
            previous_version=int(prev) if prev else None,
            updated_at=h.get("updated_at"),
        )

    def as_dict(self) -> dict:
        def up(u: Upstream | None) -> dict | None:
            return None if u is None else {"deploy_id": u.deploy_id, "url": u.url, "version": u.version}

        return {
            "stable": up(self.stable),
            "canary": up(self.canary),
            "canary_weight": self.canary_weight,
            "previous_version": self.previous_version,
            "updated_at": self.updated_at,
        }


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


class StateStore(metaclass=Singleton):  # pylint: disable=too-many-public-methods  # một hàm cho mỗi loại key
    """Singleton: một kết nối Redis dùng chung cho deployer, gateway và heartbeat của API.

    `client` chỉ truyền khi test (vd fakeredis); mặc định kết nối tới REDIS_URL.
    """

    def __init__(self, client: redis.Redis | None = None):
        self.settings = Settings()
        # Any: stub của redis-py không phân biệt decode_responses=True (mọi giá trị trả về là str)
        self.r: Any = client or redis.Redis.from_url(
            self.settings.redis_url, decode_responses=True, socket_timeout=2, socket_connect_timeout=2
        )
        self.prefix = f"skillops:{self.settings.skill_name}:"

    def key(self, *parts: str) -> str:
        return self.prefix + ":".join(parts)

    def ping(self) -> bool:
        return bool(self.r.ping())

    # ---------- routing ----------
    def get_routing(self) -> Routing:
        return Routing.from_hash(self.r.hgetall(self.key("routing")))

    def set_routing(self, **fields: str | int | None) -> None:
        """Ghi nhiều trường bằng MỘT lệnh HSET (nguyên tử): gateway không bao giờ đọc thấy routing dở dang.

        Giá trị None được ghi thành chuỗi rỗng (xóa vai trò đó).
        """
        mapping = {k: "" if v is None else str(v) for k, v in fields.items()} | {"updated_at": now_iso()}
        self.r.hset(self.key("routing"), mapping=mapping)
        log.info("state.routing.set", "Đã đổi routing", **{k: v for k, v in fields.items() if not k.endswith("_url")})

    def set_stable(self, deploy_id: str, url: str, version: int) -> None:
        """Chuyển 100% traffic sang một bản (blue-green, hoặc bước cuối của canary)."""
        self.set_routing(
            stable=deploy_id,
            stable_url=url,
            stable_version=version,
            canary=None,
            canary_url=None,
            canary_version=None,
            canary_weight=0,
        )

    def set_canary(self, deploy_id: str | None, url: str | None, version: int | None, weight: int) -> None:
        self.set_routing(canary=deploy_id, canary_url=url, canary_version=version, canary_weight=weight)

    # ---------- deployment ----------
    def put_deploy(self, deploy_id: str, **fields: str | int | None) -> None:
        self.r.hset(self.key("deploy", deploy_id), mapping={k: "" if v is None else str(v) for k, v in fields.items()})
        self.r.sadd(self.key("deploys"), deploy_id)

    def update_deploy(self, deploy_id: str, **fields: str | int | None) -> None:
        self.put_deploy(deploy_id, **fields)
        if "status" in fields:
            log.info("state.deploy.status", "Đổi trạng thái deployment", deploy_id=deploy_id, status=fields["status"])

    def get_deploy(self, deploy_id: str) -> dict[str, str] | None:
        h = self.r.hgetall(self.key("deploy", deploy_id))
        return {"id": deploy_id, **h} if h else None

    def list_deploys(self) -> list[dict[str, str]]:
        """Mọi deployment đã biết, cũ trước mới sau."""
        ids = sorted(self.r.smembers(self.key("deploys")))
        deploys = [d for i in ids if (d := self.get_deploy(i))]
        return sorted(deploys, key=lambda d: d.get("started_at", ""))

    # ---------- heartbeat ----------
    def heartbeat(self, deploy_id: str, ttl: int = HEARTBEAT_TTL_S) -> None:
        self.r.set(self.key("alive", deploy_id), now_iso(), ex=ttl)

    def last_heartbeat(self, deploy_id: str) -> str | None:
        return self.r.get(self.key("alive", deploy_id))

    # ---------- bộ đếm của gateway ----------
    def incr_inflight(self, deploy_id: str) -> None:
        self.r.incr(self.key("inflight", deploy_id))

    def decr_inflight(self, deploy_id: str) -> None:
        self.r.decr(self.key("inflight", deploy_id))

    def inflight(self, deploy_id: str) -> int:
        return max(0, int(self.r.get(self.key("inflight", deploy_id)) or 0))

    def record_result(self, deploy_id: str, ok: bool) -> None:
        self.r.incr(self.key("req", deploy_id))
        if not ok:
            self.r.incr(self.key("err", deploy_id))

    def counts(self, deploy_id: str) -> tuple[int, int]:
        """(số request, số lỗi) mà gateway đã chuyển tới bản này."""
        req, err = self.r.mget(self.key("req", deploy_id), self.key("err", deploy_id))
        return int(req or 0), int(err or 0)

    # ---------- rollout ----------
    def set_rollout(self, **fields: str | int | None) -> None:
        self.r.hset(
            self.key("rollout"),
            mapping={k: "" if v is None else str(v) for k, v in fields.items()} | {"updated_at": now_iso()},
        )

    def get_rollout(self) -> dict[str, str]:
        return self.r.hgetall(self.key("rollout"))

    def lock_holder(self) -> str | None:
        return self.r.get(self.key("lock", "rollout"))

    @contextmanager
    def rollout_lock(self, ttl_s: int) -> Iterator[str]:
        """Khóa SET NX EX: hai lệnh deploy chạy cùng lúc thì lệnh sau bị từ chối (RolloutLocked).

        Chỉ xóa khóa nếu vẫn là khóa của mình (khóa có thể đã hết hạn và bị lần khác lấy).
        """
        key = self.key("lock", "rollout")
        token = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"
        if not self.r.set(key, token, nx=True, ex=ttl_s):
            raise RolloutLocked(f"Đang có lần triển khai khác giữ khóa ({self.r.get(key)})")
        try:
            yield token
        finally:
            with self.r.pipeline() as p:
                try:
                    p.watch(key)
                    if p.get(key) == token:
                        p.multi()
                        p.delete(key)
                        p.execute()
                    else:
                        p.unwatch()
                except redis.WatchError:
                    log.warning("state.lock.lost", "Khóa rollout đã đổi chủ trong lúc nhả", token=token)

    # ---------- lịch sử ----------
    def add_event(self, event: str, **fields: str | int | float | None) -> None:
        data = {"event": event, "at": now_iso(), **{k: str(v) for k, v in fields.items() if v is not None}}
        self.r.xadd(self.key("events"), data, maxlen=EVENTS_MAXLEN, approximate=True)

    def events(self, count: int = 20) -> list[dict[str, str]]:
        """Sự kiện mới nhất trước."""
        return [fields for _, fields in self.r.xrevrange(self.key("events"), count=count)]
