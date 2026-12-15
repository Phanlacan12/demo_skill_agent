"""Trạng thái service lưu trong Redis: bản nào phục vụ, ở đâu, khỏe không, rollout gì.

Mỗi project có bảng các skill đã deploy vào nó:

    skillops:<project>:skills   hash  tên skill -> JSON (config, uri, thời điểm)

Mỗi nhóm `<skill>@<agentVersion>` có tiền tố riêng `skillops:<project>:<nhóm>:`:

    routing            hash    bản stable/canary nhận task mới, % canary, version trước
    card               string  card của agent (nhóm <skill>@<agentVersion>)
    msg:<id>, task:<id> string affinity: messageId / taskId -> deploy_id (TTL)
    deploy:<id>        hash    một tiến trình API: version, digest, url, pid, status
    deploys            set     các deploy_id đã biết
    alive:<id>         string  heartbeat do chính tiến trình agent ghi, tự hết hạn
    tasks:<id>         string  số task (active/completed/failed) trong heartbeat
    inflight:<id>      counter số request gateway đang chuyển tới bản đó (drain)
    req:<id>, err:<id> counter số request / số lỗi qua gateway (đánh giá canary)
    rollout            hash    lần triển khai gần nhất: chiến lược, giai đoạn, lỗi
    lock:rollout       string  khóa: mỗi lúc chỉ một lần triển khai
    events             stream  lịch sử sự kiện triển khai
"""

from __future__ import annotations

import json
import os
import socket
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

import redis

from skillops.deploy.project import ProjectConfig
from skillops.utils import ConfigSingleton, LogManager, Singleton

log = LogManager().get_logger(__name__)

HEARTBEAT_TTL_S = 15
EVENTS_MAXLEN = 1000

Field = str | int | float | None


class DeployStatus(StrEnum):
    """Trạng thái của một deployment (trường `status` trong deploy:<id>)."""

    STARTING = "starting"  # vừa bật, chưa qua health check
    HEALTHY = "healthy"  # qua health check + smoke test, chưa nhận traffic
    CANARY = "canary"  # đang nhận một phần traffic
    LIVE = "live"  # bản stable, nhận toàn bộ traffic (trừ phần canary)
    DRAINING = "draining"  # đã rút khỏi routing, chờ request đang chạy xong
    STOPPED = "stopped"  # đã tắt
    FAILED = "failed"  # hỏng khi triển khai, đã tắt, routing không đổi


ACTIVE_STATUSES = frozenset(
    {
        DeployStatus.STARTING,
        DeployStatus.HEALTHY,
        DeployStatus.CANARY,
        DeployStatus.LIVE,
        DeployStatus.DRAINING,
    }
)


class RolloutLocked(RuntimeError):
    """Đang có một lần triển khai khác giữ khóa."""


class RolloutError(RuntimeError):
    """Không triển khai được (bản mới không đạt, chưa có version...).

    Bản cũ vẫn phục vụ.
    """


@dataclass(frozen=True)
class Upstream:
    """Một bản API nhận traffic: deploy_id, url, version."""

    deploy_id: str
    url: str
    version: int | None

    def as_dict(self) -> dict[str, Any]:
        """Dạng dict để in JSON."""
        return {"deploy_id": self.deploy_id, "url": self.url, "version": self.version}


@dataclass(frozen=True)
class Routing:
    """Routing gateway đang dùng (đọc nguyên một hash Redis)."""

    stable: Upstream | None
    canary: Upstream | None
    canary_weight: int
    previous_version: int | None
    updated_at: str | None

    @classmethod
    def from_hash(cls, h: dict[str, str]) -> Routing:
        """Hash `routing` trong Redis -> Routing (trường rỗng = không có)."""
        prev = h.get("previous_version")
        return cls(
            stable=cls._upstream(h, "stable"),
            canary=cls._upstream(h, "canary"),
            canary_weight=int(h.get("canary_weight") or 0),
            previous_version=int(prev) if prev else None,
            updated_at=h.get("updated_at"),
        )

    @staticmethod
    def _upstream(h: dict[str, str], role: str) -> Upstream | None:
        """Bản ở vai `role` (stable / canary), None nếu chưa có."""
        if not h.get(role) or not h.get(f"{role}_url"):
            return None
        version = h.get(f"{role}_version")
        return Upstream(h[role], h[f"{role}_url"], int(version) if version else None)

    def as_dict(self) -> dict[str, Any]:
        """Dạng dict để in JSON."""
        return {
            "stable": self.stable.as_dict() if self.stable else None,
            "canary": self.canary.as_dict() if self.canary else None,
            "canary_weight": self.canary_weight,
            "previous_version": self.previous_version,
            "updated_at": self.updated_at,
        }


class TrafficCounters:
    """Heartbeat của API và bộ đếm request của gateway (một phần của SkillState)."""

    def __init__(self, r: Any, key: Callable[..., str]) -> None:
        """r: client Redis; key: hàm dựng key có tiền tố của SkillState."""
        self.r = r
        self.key = key

    def heartbeat(
        self,
        deploy_id: str,
        tasks: dict[str, int] | None = None,
        ttl: int = HEARTBEAT_TTL_S,
    ) -> None:
        """Agent báo còn sống (+ số task theo nhóm): key tự hết hạn sau ttl giây."""
        self.r.set(self.key("alive", deploy_id), SkillState.now_iso(), ex=ttl)
        if tasks is not None:
            self.r.set(self.key("tasks", deploy_id), json.dumps(tasks), ex=ttl)

    def tasks(self, deploy_id: str) -> dict[str, int] | None:
        """Số task agent báo trong heartbeat gần nhất (None nếu đã hết hạn)."""
        raw = self.r.get(self.key("tasks", deploy_id))
        return json.loads(raw) if raw else None

    def last_heartbeat(self, deploy_id: str) -> str | None:
        """Thời điểm heartbeat gần nhất, None nếu đã hết hạn."""
        return self.r.get(self.key("alive", deploy_id))

    def incr_inflight(self, deploy_id: str) -> None:
        """Gateway bắt đầu chuyển một request tới bản này."""
        self.r.incr(self.key("inflight", deploy_id))

    def decr_inflight(self, deploy_id: str) -> None:
        """Request tới bản này đã xong."""
        self.r.decr(self.key("inflight", deploy_id))

    def inflight(self, deploy_id: str) -> int:
        """Số request gateway đang chuyển tới bản này."""
        return max(0, int(self.r.get(self.key("inflight", deploy_id)) or 0))

    def record_result(self, deploy_id: str, ok: bool) -> None:
        """Đếm một request (và một lỗi nếu ok=False)."""
        self.r.incr(self.key("req", deploy_id))
        if not ok:
            self.r.incr(self.key("err", deploy_id))

    def counts(self, deploy_id: str) -> tuple[int, int]:
        """(số request, số lỗi) mà gateway đã chuyển tới bản này."""
        req, err = self.r.mget(self.key("req", deploy_id), self.key("err", deploy_id))
        return int(req or 0), int(err or 0)


class FrontState:
    """Phần mặt tiền agent của một nhóm: card, affinity (một phần của SkillState)."""

    def __init__(self, r: Any, key: Callable[..., str]) -> None:
        """r: client Redis; key: hàm dựng key có tiền tố của SkillState."""
        self.r = r
        self.key = key

    def set_card(self, card: dict[str, Any]) -> None:
        """Card của nhóm (agent mà BE thấy), ghi lúc deploy bản đạt kiểm tra."""
        self.r.set(self.key("card"), json.dumps(card, ensure_ascii=False))

    def get_card(self) -> dict[str, Any] | None:
        """Card của nhóm; None nếu chưa deploy bản nào."""
        raw = self.r.get(self.key("card"))
        return json.loads(raw) if raw else None

    def set_affinity(self, kind: str, key: str, deploy_id: str, ttl: int) -> None:
        """`msg:<messageId>` / `task:<taskId>` -> bản đã nhận, tự hết hạn sau ttl."""
        self.r.set(self.key(kind, key), deploy_id, ex=ttl)

    def get_affinity(self, kind: str, key: str) -> str | None:
        """Bản đã nhận messageId / task (None nếu không có / đã hết hạn)."""
        return self.r.get(self.key(kind, key)) if key else None


class RedisClients(metaclass=Singleton):
    """Singleton: mỗi redis_url một client (trả về str), dùng chung trong tiến trình.

    Tiến trình API dùng nó để gửi heartbeat mà không cần config của project; test
    đặt sẵn client giả bằng `put`.
    """

    def __init__(self) -> None:
        """Chưa có client nào."""
        self.clients: dict[str, Any] = {}

    def get(self, url: str) -> Any:
        """Client của url (tạo ở lần đầu)."""
        if url not in self.clients:
            self.clients[url] = redis.Redis.from_url(
                url, decode_responses=True, socket_timeout=2, socket_connect_timeout=2
            )
        return self.clients[url]

    def put(self, url: str, client: Any) -> None:
        """Dùng client cho trước cho url (vd fakeredis khi test)."""
        self.clients[url] = client


class StateStore(metaclass=ConfigSingleton):
    """Singleton: Redis của một project; các skill đã deploy vào project.

    client: chỉ truyền khi test (vd fakeredis); mặc định kết nối redis_url.
    """

    def __init__(self, cfg: ProjectConfig, client: Any = None) -> None:
        """Kết nối Redis của project."""
        self.cfg = cfg
        # Any: stub của redis-py không phân biệt decode_responses=True
        self.r: Any = client or RedisClients().get(cfg.redis_url)
        self._skills: dict[str, SkillState] = {}

    def key(self, *parts: str) -> str:
        """Key Redis có tiền tố của project."""
        return f"skillops:{self.cfg.project}:" + ":".join(parts)

    def skill(self, name: str) -> SkillState:
        """Trạng thái của một skill trong project."""
        if name not in self._skills:
            self._skills[name] = SkillState(self.r, self.key(name) + ":")
        return self._skills[name]

    def register(self, group: str) -> None:
        """Ghi nhóm `<skill>@<agentVersion>` vào project (gateway nhận agent đó)."""
        skill, _, version = group.partition("@")
        info = {
            "skill": skill,
            "agent_version": version,
            "uri": self.cfg.skill_config(skill).uri(),
            "registered_at": SkillState.now_iso(),
        }
        self.r.hset(self.key("skills"), group, json.dumps(info, ensure_ascii=False))

    def unregister(self, name: str) -> None:
        """Bỏ skill khỏi project (gateway trả 404 cho /<tên skill>/...)."""
        self.r.hdel(self.key("skills"), name)

    def skills(self) -> dict[str, dict[str, Any]]:
        """Các nhóm đã deploy: `<skill>@<agentVersion>` -> {skill, uri, ...}."""
        raw = self.r.hgetall(self.key("skills"))
        return {name: json.loads(info) for name, info in sorted(raw.items())}

    def used_ports(self) -> set[int]:
        """Cổng của mọi API còn chạy trong project (mọi skill)."""
        return {
            int(d["port"])
            for name in self.skills()
            for d in self.skill(name).active_deploys()
            if d.get("port")
        }

    def ping(self) -> bool:
        """Redis có trả lời không."""
        return bool(self.r.ping())


class SkillState:
    """Trạng thái của một skill trong Redis (thuộc về StateStore, theo tiền tố)."""

    def __init__(self, r: Any, prefix: str) -> None:
        """r: client Redis; prefix: `skillops:<project>:<tên skill>:`."""
        self.r = r
        self.prefix = prefix
        self.traffic = TrafficCounters(self.r, self.key)
        self.front = FrontState(self.r, self.key)

    @staticmethod
    def now_iso() -> str:
        """Thời điểm hiện tại dạng ISO (giờ máy, kèm múi giờ)."""
        return time.strftime("%Y-%m-%dT%H:%M:%S%z")

    @staticmethod
    def _mapping(fields: dict[str, Field]) -> dict[str, str]:
        """Giá trị thành chuỗi; None thành chuỗi rỗng (xóa giá trị)."""
        return {k: "" if v is None else str(v) for k, v in fields.items()}

    def key(self, *parts: str) -> str:
        """Key Redis có tiền tố của skill."""
        return self.prefix + ":".join(parts)

    # ---------- routing ----------
    def get_routing(self) -> Routing:
        """Routing hiện tại."""
        return Routing.from_hash(self.r.hgetall(self.key("routing")))

    def set_routing(self, **fields: Field) -> None:
        """Ghi nhiều trường bằng MỘT lệnh HSET (nguyên tử).

        Gateway không bao giờ đọc thấy routing dở dang.
        """
        mapping = self._mapping(fields) | {"updated_at": self.now_iso()}
        self.r.hset(self.key("routing"), mapping=mapping)
        shown = {k: v for k, v in fields.items() if not k.endswith("_url")}
        log.info("state.routing.set", "Đã đổi routing", **shown)

    def set_stable(self, deploy_id: str, url: str, version: int) -> None:
        """Chuyển 100% traffic sang một bản (blue-green, bước cuối của canary)."""
        self.set_routing(
            stable=deploy_id,
            stable_url=url,
            stable_version=version,
            canary=None,
            canary_url=None,
            canary_version=None,
            canary_weight=0,
        )

    def set_canary(
        self, deploy_id: str | None, url: str | None, version: int | None, weight: int
    ) -> None:
        """Cho bản canary nhận `weight` % traffic (None: bỏ canary)."""
        self.set_routing(
            canary=deploy_id,
            canary_url=url,
            canary_version=version,
            canary_weight=weight,
        )

    def clear_routing(self) -> None:
        """Không bản nào nhận traffic (undeploy)."""
        self.set_routing(stable=None, stable_url=None, stable_version=None)
        self.set_canary(None, None, None, 0)

    # ---------- deployment ----------
    def put_deploy(self, deploy_id: str, **fields: Field) -> None:
        """Ghi các trường của một deployment."""
        self.r.hset(self.key("deploy", deploy_id), mapping=self._mapping(fields))
        self.r.sadd(self.key("deploys"), deploy_id)

    def update_deploy(self, deploy_id: str, **fields: Field) -> None:
        """Như put_deploy, kèm log khi đổi status."""
        self.put_deploy(deploy_id, **fields)
        if "status" in fields:
            log.info(
                "state.deploy.status",
                "Đổi trạng thái deployment",
                deploy_id=deploy_id,
                status=fields["status"],
            )

    def get_deploy(self, deploy_id: str) -> dict[str, str] | None:
        """Một deployment (kèm id), None nếu không có."""
        h = self.r.hgetall(self.key("deploy", deploy_id))
        return {"id": deploy_id, **h} if h else None

    def list_deploys(self) -> list[dict[str, str]]:
        """Mọi deployment đã biết, cũ trước mới sau."""
        ids = sorted(self.r.smembers(self.key("deploys")))
        deploys = [d for i in ids if (d := self.get_deploy(i))]
        return sorted(deploys, key=lambda d: d.get("started_at", ""))

    def active_deploys(self) -> list[dict[str, str]]:
        """Các deployment còn chạy (chưa stopped / failed)."""
        return [d for d in self.list_deploys() if d.get("status") in ACTIVE_STATUSES]

    # ---------- rollout ----------
    def set_rollout(self, **fields: Field) -> None:
        """Ghi trạng thái lần triển khai hiện tại."""
        mapping = self._mapping(fields) | {"updated_at": self.now_iso()}
        self.r.hset(self.key("rollout"), mapping=mapping)

    def get_rollout(self) -> dict[str, str]:
        """Lần triển khai gần nhất ({} nếu chưa có)."""
        return self.r.hgetall(self.key("rollout"))

    def lock_holder(self) -> str | None:
        """Ai đang giữ khóa rollout, None nếu không ai."""
        return self.r.get(self.key("lock", "rollout"))

    @contextmanager
    def rollout_lock(self, ttl_s: int) -> Iterator[str]:
        """Khóa SET NX EX: hai lệnh deploy cùng lúc thì lệnh sau bị từ chối.

        Chỉ xóa khóa nếu vẫn là khóa của mình (khóa có thể đã hết hạn và bị lần
        khác lấy).
        """
        key = self.key("lock", "rollout")
        token = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"
        if not self.r.set(key, token, nx=True, ex=ttl_s):
            raise RolloutLocked(
                f"Đang có lần triển khai khác giữ khóa ({self.r.get(key)})"
            )
        try:
            yield token
        finally:
            self._release(key, token)

    def _release(self, key: str, token: str) -> None:
        """Xóa khóa nếu vẫn đúng token (WATCH/MULTI: không xóa khóa người khác)."""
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
                log.warning(
                    "state.lock.lost",
                    "Khóa rollout đã đổi chủ trong lúc nhả",
                    token=token,
                )

    # ---------- lịch sử ----------
    def add_event(self, event: str, **fields: Field) -> None:
        """Thêm một sự kiện vào stream `events` (giữ khoảng EVENTS_MAXLEN)."""
        data = {"event": event, "at": self.now_iso()}
        data |= {k: str(v) for k, v in fields.items() if v is not None}
        self.r.xadd(self.key("events"), data, maxlen=EVENTS_MAXLEN, approximate=True)

    def events(self, count: int = 20) -> list[dict[str, str]]:
        """Sự kiện mới nhất trước."""
        entries = self.r.xrevrange(self.key("events"), count=count)
        return [entry for _, entry in entries]
