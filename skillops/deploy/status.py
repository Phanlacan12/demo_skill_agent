"""Ảnh chụp trạng thái một skill trong project: routing, API đang chạy, cảnh báo.

`skillops status` và GET /gateway/status in nội dung này cho từng skill.
"""

from __future__ import annotations

from typing import Any

from mlflow.exceptions import MlflowException

from skillops.deploy.checks import RolloutChecks
from skillops.deploy.deps import DeployDeps
from skillops.deploy.project import ProjectConfig
from skillops.deploy.state import ACTIVE_STATUSES, DeployStatus, Routing, SkillState
from skillops.utils import LogManager

log = LogManager().get_logger(__name__)

ACTIVE_FIELDS = ("id", "version", "status", "url", "pid", "started_at", "live_at")
PAST_FIELDS = ("id", "version", "status", "stopped_at", "error")


class StatusReport:
    """Đọc Redis + hỏi /health từng API đang chạy của một skill (thuộc về Deployer).

    Chỉ cần config của project: alias và lớp API lấy từ `skills.<tên>`.
    """

    def __init__(
        self,
        cfg: ProjectConfig,
        name: str,
        deps: DeployDeps,
        state: SkillState,
    ) -> None:
        """Dùng chung phụ thuộc của Deployer."""
        self.name = name
        self.skill = cfg.skill_config(name)
        self.api = cfg.packaging(name).api.cls or "skillops.api:SkillAPI"
        self.deps = deps
        self.state = state

    def build(self, history: int = 5) -> dict[str, Any]:
        """prod_version, routing, rollout, deployments, history, warnings."""
        state = self.state
        routing = state.get_routing()
        deploys: list[dict[str, Any]] = []
        past: list[dict[str, Any]] = []
        for d in state.list_deploys():
            if d.get("status") in ACTIVE_STATUSES:
                deploys.append(self._active(d))
            else:
                past.append({k: d.get(k) for k in PAST_FIELDS if d.get(k)})
        prod_version = self._prod_version()
        return {
            "skill": self.skill.uri(),
            "api": self.api,
            "prod_version": prod_version,
            "routing": routing.as_dict(),
            "rollout": state.get_rollout() or None,
            "deployments": deploys,
            "history": past[-history:],
            "warnings": self._warnings(routing, deploys, prod_version),
        }

    def _prod_version(self) -> int | None:
        """Version đang mang alias; MLflow tắt vẫn xem được trạng thái service."""
        try:
            prod = self.deps.registry.resolve(self.name)
        except (MlflowException, OSError):
            log.warning("status.registry.unreachable", "Không hỏi được Skill Registry")
            return None
        return int(prod.version) if prod else None

    def _active(self, d: dict[str, str]) -> dict[str, Any]:
        """Một API đang chạy, kèm kiểm tra sống thật."""
        traffic = self.state.traffic
        pid = int(d["pid"]) if d.get("pid") else None
        return {
            **{k: d.get(k) for k in ACTIVE_FIELDS},
            "process_running": self.deps.launcher.is_running(pid),
            "last_heartbeat": traffic.last_heartbeat(d["id"]),
            "inflight": traffic.inflight(d["id"]),
            "requests_errors": traffic.counts(d["id"]),
            "health": RolloutChecks.probe(self.deps.http, d),
        }

    def _warnings(
        self,
        routing: Routing,
        deploys: list[dict[str, Any]],
        prod_version: int | None,
    ) -> list[str]:
        """Các bất thường cần người vận hành xử lý."""
        alias = self.skill.alias
        warnings = []
        by_id = {d["id"]: d for d in deploys}
        if routing.stable is None:
            warnings.append("Chưa có bản nào nhận traffic: chạy `skillops deploy`")
        elif not by_id.get(routing.stable.deploy_id, {}).get("health", {}).get("ok"):
            warnings.append(
                f"Bản stable {routing.stable.deploy_id} không trả lời /health"
            )
        stable_version = routing.stable.version if routing.stable else None
        if (
            None not in (stable_version, prod_version)
            and stable_version != prod_version
        ):
            warnings.append(
                f"@{alias} là v{prod_version} nhưng đang phục vụ v{stable_version}: "
                "chạy `skillops deploy` (hoặc đây là rollback có chủ đích)"
            )
        serving = (DeployStatus.LIVE, DeployStatus.CANARY)
        for d in deploys:
            if d["status"] in serving and not d["last_heartbeat"]:
                warnings.append(f"{d['id']} không còn gửi heartbeat")
        if (holder := self.state.lock_holder()) is not None:
            warnings.append(f"Đang có lần triển khai chạy ({holder})")
        return warnings
