"""Gateway là mặt tiền của agent: BE chỉ thấy MỘT agent (docs/chuan-hoa-a2a.md, mục 2).

    GET  /<skill>/<agentVersion>/.well-known/agent-card.json   I1 card (từ Redis)
    GET  /<skill>/<agentVersion>/health                        I2 {status: UP}
    POST /<skill>/<agentVersion>/a2a                           I3–I8 JSON-RPC

`/<skill>/...` (không có agentVersion) là bí danh của agent_version hiện hành trong
file project. Mỗi `<skill>@<agentVersion>` là một nhóm định tuyến (SkillState).

/a2a: kiểm X-API-Key và trần thân, parse JSON-RPC rồi chọn bản build:

- SendMessage có messageId đã thấy -> đúng bản đã nhận (I4);
- SendMessage mới -> chọn theo rollout của nhóm (stable / canary x%), không nối
  được thì thử stable một lần (chưa gửi được nên an toàn); ghi `msg:` / `task:`;
- GetTask / CancelTask -> bản giữ task theo `task:` (I5);
- mọi sự cố nội bộ -> mã của hợp đồng (I8): không có bản sẵn sàng -32005, bản giữ
  task đã mất -32001.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx
import redis

from skillops.a2a.card import AgentCard
from skillops.a2a.command import RunCommand, run_part
from skillops.a2a.core import RpcCode, RpcFault
from skillops.a2a.server import ServerSettings, parse_rpc
from skillops.config import SEMVER
from skillops.deploy.project import ProjectConfig
from skillops.deploy.state import SkillState, StateStore, Upstream
from skillops.utils import LogManager

log = LogManager().get_logger(__name__)

API_KEY_HEADER = "x-api-key"
CARD_PATH = ".well-known/agent-card.json"
DEFAULT_AFFINITY_S = 5 * 3600  # không đọc được limits.deadline: 4 giờ + 1 giờ
AFFINITY_GRACE_S = 3600
DEFAULT_MAX_REQUEST_BYTES = 262144  # chưa có card: trần mặc định của hợp đồng
MAX_AFFINITY_S = 8 * 24 * 3600  # hợp đồng: deadline ≤ 7 ngày


@dataclass(frozen=True)
class Reply:
    """Response trả BE: mã HTTP + thân JSON."""

    status: int
    body: dict[str, Any]

    @classmethod
    def rpc_error(cls, rid: Any, code: int, message: str, status: int = 200) -> Reply:
        """Lỗi JSON-RPC theo mã của hợp đồng."""
        err = {"code": code, "message": message}
        return cls(status, {"jsonrpc": "2.0", "id": rid, "error": err})


@dataclass(frozen=True)
class Target:
    """Nhóm định tuyến mà một đường dẫn trỏ tới."""

    skill: str
    agent_version: str
    rest: str

    @property
    def group(self) -> str:
        """`<skill>@<agentVersion>`."""
        return f"{self.skill}@{self.agent_version}"


def affinity_ttl(cmd: RunCommand) -> int:
    """TTL của msg: / task: = tới limits.deadline + 1 giờ (trong (0, 8 ngày])."""
    try:
        deadline = cmd.deadline
    except ValueError:
        deadline = None
    if deadline is None:
        return DEFAULT_AFFINITY_S
    left = (deadline - datetime.now(UTC)).total_seconds() + AFFINITY_GRACE_S
    return int(min(max(left, 60), MAX_AFFINITY_S))


class AgentFacade:
    """A0 / A1 / A2–A4 của mọi agent trong project, định tuyến theo Redis."""

    def __init__(
        self, cfg: ProjectConfig, store: StateStore, gateway: Any, http: httpx.Client
    ) -> None:
        """gateway: skillops.deploy.gateway.Gateway (routing, pick, bộ đếm)."""
        self.cfg = cfg
        self.store = store
        self.gateway = gateway
        self.http = http

    # ---------- đường dẫn ----------
    def target(self, path: str) -> Target | None:
        """`<skill>[/<agentVersion>]/<rest>` -> Target; None nếu không phải agent."""
        parts = path.strip("/").split("/")
        if not parts or not parts[0]:
            return None
        skill, rest = parts[0], parts[1:]
        if rest and SEMVER.match(rest[0]):
            version, rest = rest[0], rest[1:]
        else:
            version = self.cfg.packaging(skill).a2a.agent_version
        if not version or f"{skill}@{version}" not in self.gateway.skills():
            return None
        return Target(skill, version, "/".join(rest))

    def handle(self, method: str, target: Target, headers: dict, body: bytes) -> Reply:
        """Một request tới mặt tiền của agent."""
        state = self.store.skill(target.group)
        if method == "GET" and target.rest == CARD_PATH:
            return self.card(target, state)
        if method == "GET" and target.rest == "health":
            return self.health(target)
        if method == "POST" and target.rest == "a2a":
            return self.a2a(target, state, headers, body)
        return Reply(404, {"detail": f"Agent không có {method} /{target.rest}"})

    # ---------- A1, A0 ----------
    def stored_card(self, state: SkillState) -> AgentCard | None:
        """Card của nhóm (ghi lúc deploy); None nếu chưa có / Redis lỗi."""
        try:
            raw = state.front.get_card()
        except redis.RedisError:
            return None
        return AgentCard(raw) if raw else None

    def url(self, target: Target) -> str:
        """URL /a2a của nhóm mà BE gọi."""
        return f"{self.cfg.public_url}/{target.skill}/{target.agent_version}/a2a"

    def card(self, target: Target, state: SkillState) -> Reply:
        """A1: card của agent, interface trỏ về gateway (I1)."""
        card = self.stored_card(state)
        if card is None:
            return Reply(503, {"detail": f"{target.group} chưa có bản nào phục vụ"})
        return Reply(200, card.render(self.url(target)))

    def health(self, target: Target) -> Reply:
        """A0: UP khi nhóm còn bản stable (I2)."""
        routing = self.gateway.routing(target.group)
        if routing and (routing.stable or routing.canary):
            return Reply(200, {"status": "UP", "agent": target.group})
        return Reply(503, {"status": "DOWN", "agent": target.group})

    # ---------- A2–A4 ----------
    def a2a(
        self, target: Target, state: SkillState, headers: dict, body: bytes
    ) -> Reply:
        """Xác thực, parse, định tuyến theo phương thức."""
        card = self.stored_card(state)
        keys = self.cfg.a2a(target.skill).api_keys
        settings = ServerSettings(self.url(target), keys)
        rid: Any = None
        try:
            if not settings.accepts(headers.get(API_KEY_HEADER, "")):
                raise RpcFault(RpcCode.TASK_NOT_FOUND, "X-API-Key sai hoặc thiếu", 401)
            limit = card.max_request_bytes if card else DEFAULT_MAX_REQUEST_BYTES
            rid, method, params = parse_rpc(body, limit)
            if card is None:
                raise RpcFault(RpcCode.BUSY, "Agent chưa sẵn sàng")
            if method == "SendMessage":
                call = (rid, params, headers, body)
                return self.send_message(target, state, card, call)
            if method in ("GetTask", "CancelTask"):
                return self.task_call(state, rid, params, headers, body)
            raise RpcFault(RpcCode.METHOD_NOT_FOUND, f"Không hỗ trợ {method}")
        except RpcFault as f:
            return Reply.rpc_error(rid, f.code, f.message, f.http_status)

    def send_message(
        self,
        target: Target,
        state: SkillState,
        card: AgentCard,
        call: tuple[Any, dict[str, Any], dict, bytes],
    ) -> Reply:
        """Task mới theo chiến lược; gửi lặp messageId về đúng bản cũ (I4).

        call = (id, params, headers, thân request gốc).
        """
        rid, params, headers, body = call
        msg = params.get("message") or {}
        mid = str(msg.get("messageId") or "")
        run = run_part(msg)
        if run is None:
            raise RpcFault(RpcCode.INVALID_PARAMS, "Thiếu data part ar.run.v1")
        cmd = RunCommand(run)
        if (cmd.agent_code, cmd.agent_version) != (card.code, card.version):
            raise RpcFault(
                RpcCode.INVALID_PARAMS,
                f"Lệnh cho {cmd.agent_code}@{cmd.agent_version}, agent là "
                f"{card.code}@{card.version}",
            )
        owner = self.owner(state, "msg", mid) if mid else None
        if owner is not None:
            reply = self.forward(state, owner, headers, body)
            if reply is not None:
                return reply
        reply, upstream = self.forward_new(target, state, headers, body)
        if upstream is None:  # gateway tự trả lời: giữ id của lời gọi
            reply.body["id"] = rid
        result = reply.body.get("result") or {}
        if upstream and result.get("id"):
            ttl = affinity_ttl(cmd)
            self.remember(state, "task", str(result["id"]), upstream, ttl)
            if mid:
                self.remember(state, "msg", mid, upstream, ttl)
        return reply

    def forward_new(
        self, target: Target, state: SkillState, headers: dict, body: bytes
    ) -> tuple[Reply, str | None]:
        """Task mới: bản theo rollout; không nối được thì stable một lần; hết: -32005.

        Trả (reply, deploy_id đã nhận).
        """
        routing = self.gateway.routing(target.group)
        first = self.gateway.pick(routing) if routing else None
        tried: set[str] = set()
        for up in (first, routing.stable if routing else None):
            if up is None or up.deploy_id in tried:
                continue
            tried.add(up.deploy_id)
            reply = self.forward(state, up, headers, body)
            if reply is not None:
                return reply, up.deploy_id
        busy = Reply.rpc_error(
            None, RpcCode.BUSY, "Không có bản nào sẵn sàng nhận task"
        )
        return busy, None

    def task_call(
        self,
        state: SkillState,
        rid: Any,
        params: dict[str, Any],
        headers: dict,
        body: bytes,
    ) -> Reply:
        """GetTask / CancelTask tới đúng bản giữ task; mất bản giữ task: -32001 (I5)."""
        owner = self.owner(state, "task", str(params.get("id") or ""))
        reply = self.forward(state, owner, headers, body) if owner else None
        if reply is None:
            return Reply.rpc_error(rid, RpcCode.TASK_NOT_FOUND, "Không có task")
        return reply

    # ---------- affinity ----------
    def owner(self, state: SkillState, kind: str, key: str) -> Upstream | None:
        """Bản đang giữ task / messageId (còn chạy); None nếu không có / Redis lỗi."""
        try:
            deploy_id = state.front.get_affinity(kind, key)
            d = state.get_deploy(deploy_id) if deploy_id else None
        except redis.RedisError:
            return None
        if not d or not d.get("url"):
            return None
        return Upstream(
            d["id"], d["url"], int(d["version"]) if d.get("version") else None
        )

    @staticmethod
    def remember(
        state: SkillState, kind: str, key: str, upstream: str, ttl: int
    ) -> None:
        """Ghi affinity; Redis lỗi chỉ cảnh báo (task vẫn chạy, GetTask sẽ -32001)."""
        try:
            state.front.set_affinity(kind, key, upstream, ttl)
        except redis.RedisError as e:
            log.warning(
                "gateway.affinity.failed", "Không ghi được affinity", error=str(e)
            )

    # ---------- chuyển tiếp ----------
    def forward(
        self, state: SkillState, up: Upstream, headers: dict, body: bytes
    ) -> Reply | None:
        """POST /a2a tới một bản; None nếu không kết nối được hoặc bản đó lỗi 5xx."""
        traffic = state.traffic
        send = {"content-type": "application/json"}
        for name in (API_KEY_HEADER, "x-request-id"):
            if headers.get(name):
                send[name] = headers[name]
        t0 = time.perf_counter()
        self.gateway.count(traffic.incr_inflight, up.deploy_id)
        try:
            r = self.http.post(f"{up.url}/a2a", content=body, headers=send)
        except httpx.TransportError as e:
            self.gateway.count(traffic.record_result, up.deploy_id, False)
            log.warning(
                "gateway.upstream.failed",
                "Không gọi được bản build",
                deploy_id=up.deploy_id,
                error=type(e).__name__,
            )
            return None
        finally:
            self.gateway.count(traffic.decr_inflight, up.deploy_id)
        self.gateway.count(traffic.record_result, up.deploy_id, r.status_code < 500)
        log.debug(
            "gateway.forward",
            "",
            deploy_id=up.deploy_id,
            status=r.status_code,
            duration_ms=round((time.perf_counter() - t0) * 1000, 1),
        )
        if r.status_code >= 500:
            return None
        try:
            return Reply(r.status_code, r.json())
        except ValueError:
            return None
