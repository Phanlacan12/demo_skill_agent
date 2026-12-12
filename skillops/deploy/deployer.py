"""Triển khai bản mới không gián đoạn: dựng API mới, kiểm tra, chuyển traffic, tắt cũ.

    launch   bật tiến trình API mới ghim đúng version (ProcessLauncher)
    health   chờ /health trả đúng version + digest như trong Skill Registry
    smoke    gọi thử route gọi skill vài câu đầu của goldset
    switch   bluegreen: chuyển 100% một lần | canary: tăng dần theo canary.steps,
             lỗi vượt ngưỡng thì rút lại
    drain    rút bản cũ khỏi routing, chờ request đang chạy về 0 (drain_timeout_s)
    stop     tắt tiến trình API cũ

Hỏng ở launch / health / smoke / canary: tắt bản mới, routing GIỮ NGUYÊN, bản cũ
tiếp tục phục vụ. Mọi trạng thái nằm trong Redis của project (StateStore). Deploy
thành công thì skill được đăng ký vào project: gateway của project nhận
/<tên skill>/...

    from skillops.deploy.deployer import Deployer

    Deployer(project_cfg).deploy(skill_cfg, strategy="canary")
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from skillops.config import ConfigLoader, SkillOpsConfig
from skillops.deploy.checks import RolloutChecks
from skillops.deploy.deps import DeployDeps
from skillops.deploy.project import ProjectConfig, RolloutStrategy
from skillops.deploy.state import DeployStatus, RolloutError
from skillops.utils import ConfigSingleton, LogManager

log = LogManager().get_logger(__name__)

# chờ sau khi đổi routing: request gateway vừa chọn bản cũ kịp tăng bộ đếm inflight
SWITCH_GRACE_S = 1.0

__all__ = ["DeployResult", "Deployer", "RolloutError", "SkillRollout"]


@dataclass(frozen=True)
class DeployResult:
    """Kết quả một lần deploy / rollback (in JSON ra stdout)."""

    ok: bool
    version: int | None
    deploy_id: str | None
    message: str
    skill: str | None = None
    project: str | None = None

    def as_dict(self) -> dict[str, Any]:
        """Dạng dict để in JSON."""
        return {
            "project": self.project,
            "skill": self.skill,
            "ok": self.ok,
            "version": self.version,
            "deploy_id": self.deploy_id,
            "message": self.message,
        }


class Deployer(metaclass=ConfigSingleton):
    """Singleton: deploy skill vào một project; rollback / undeploy / status.

    deps bỏ trống: Redis, MLflow, tiến trình thật (DeployDeps.default).
    """

    def __init__(self, cfg: ProjectConfig, deps: DeployDeps | None = None) -> None:
        """Dựng phụ thuộc dùng chung cho mọi skill của project."""
        self.cfg = cfg
        self.deps = deps or DeployDeps.default(cfg)

    def skill(self, skill: SkillOpsConfig) -> SkillRollout:
        """Bộ triển khai của một skill trong project."""
        return SkillRollout(self.cfg, self.deps, skill)

    def deploy(
        self,
        skill: SkillOpsConfig,
        version: int | None = None,
        strategy: str | None = None,
    ) -> DeployResult:
        """Deploy skill vào project (mặc định version đang mang alias)."""
        return self.skill(skill).deploy(version, strategy)

    def rollback(
        self, skill: SkillOpsConfig, strategy: str | None = None
    ) -> DeployResult:
        """Dựng lại version phục vụ trước đó của skill trong project."""
        return self.skill(skill).rollback(strategy)

    def names(self, skill: SkillOpsConfig | None) -> list[str]:
        """Tên skill cần xử lý: skill được chỉ định, không thì mọi skill của project."""
        return [skill.skill.name] if skill else list(self.deps.state.skills())

    def undeploy(self, skill: SkillOpsConfig | None = None) -> dict[str, list[str]]:
        """Tắt API và gỡ skill khỏi project (bỏ trống: mọi skill của project)."""
        return {name: self._undeploy(name) for name in self.names(skill)}

    def _undeploy(self, name: str) -> list[str]:
        """Tắt mọi API của một skill, xóa routing, gỡ khỏi project."""
        store = self.deps.state
        state = store.skill(name)
        with state.rollout_lock(60):
            state.clear_routing()
            stopped = []
            for d in state.active_deploys():
                pid = int(d["pid"]) if d.get("pid") else None
                self.deps.launcher.stop(pid, int(d["port"]))
                state.update_deploy(
                    d["id"], status=DeployStatus.STOPPED, stopped_at=state.now_iso()
                )
                stopped.append(d["id"])
            store.unregister(name)
            state.add_event("deploy.undeploy", stopped=",".join(stopped))
            log.info("deploy.undeploy", "Đã tắt mọi API", skill=name, stopped=stopped)
            return stopped

    def status(
        self, skill: SkillOpsConfig | None = None, history: int = 5
    ) -> dict[str, Any]:
        """Trạng thái project: từng skill (StatusReport) và cảnh báo gộp."""
        from skillops.deploy.status import StatusReport

        registered = self.deps.state.skills()
        skills = {}
        for name in self.names(skill):
            cfg = skill or self._registered_config(registered.get(name, {}))
            state = self.deps.state.skill(name)
            report = StatusReport(name, cfg, self.deps, state).build(history)
            skills[name] = {"route": f"/{name}", **report}
        return {
            "project": self.cfg.project,
            "gateway": self.cfg.gateway_url,
            "skills": skills,
            "warnings": [
                f"{n}: {w}" for n, st in skills.items() for w in st["warnings"]
            ],
        }

    @staticmethod
    def _registered_config(info: dict[str, Any]) -> SkillOpsConfig | None:
        """Config của skill theo đường dẫn đã đăng ký; không đọc được -> None."""
        path = info.get("config")
        if not path:
            return None
        try:
            return ConfigLoader().load(path)
        except (OSError, ValueError) as e:
            log.warning(
                "status.config.unreadable",
                "Không đọc được config đã đăng ký của skill",
                config=path,
                error=str(e),
            )
            return None


class SkillRollout:
    """Deploy / rollback MỘT skill trong project.

    Thuộc về Deployer (dùng chung phụ thuộc), mỗi lần gọi một instance.
    """

    def __init__(
        self, cfg: ProjectConfig, deps: DeployDeps, skill: SkillOpsConfig
    ) -> None:
        """Trạng thái Redis và bộ kiểm tra của riêng skill này trong project."""
        self.cfg = cfg
        self.deps = deps
        self.skill = skill
        self.name = cfg.check_skill_name(skill.skill.name)
        self.state = deps.state.skill(self.name)
        self.checks = RolloutChecks(cfg, deps, skill, self.state)

    # ================= triển khai =================
    def deploy(
        self, version: int | None = None, strategy: str | None = None
    ) -> DeployResult:
        """Triển khai `version` (mặc định version đang mang alias)."""
        strategy = self.cfg.strategy(strategy)
        state = self.state
        target = self.deps.registry.resolve(self.skill, version)
        if target is None:
            raise RolloutError(
                f"Chưa có version nào mang {self.skill.skill.uri()}; chạy promote trước"
            )
        target_version = int(target.version)
        with (
            state.rollout_lock(self._lock_ttl()),
            LogManager.bind_context(
                project=self.cfg.project,
                skill=self.name,
                rollout_version=target_version,
            ),
        ):
            routing = state.get_routing()
            old = state.get_deploy(routing.stable.deploy_id) if routing.stable else None
            old_ok = bool(old and RolloutChecks.probe(self.deps.http, old)["ok"])
            if old and old_ok and int(old["version"]) == target_version:
                log.info(
                    "deploy.skip",
                    "Bản này đang phục vụ rồi, không làm gì",
                    deploy_id=old["id"],
                )
                self.deps.state.register(self.skill)
                return self._result(True, target_version, old["id"], "đang phục vụ sẵn")
            if strategy == RolloutStrategy.CANARY and not old_ok:
                # chưa có bản cũ, hoặc bản cũ đã chết: chia traffic chỉ sinh lỗi
                log.warning(
                    "deploy.canary.skipped",
                    "Không có bản stable khỏe để chạy canary, chuyển thẳng 100%",
                )
                strategy = RolloutStrategy.BLUEGREEN
            return self._rollout(target_version, target.digest or "", old, strategy)

    def rollback(self, strategy: str | None = None) -> DeployResult:
        """Dựng lại version phục vụ trước đó, theo cùng quy trình kiểm tra.

        Bản cũ đã tắt nên phải dựng lại. Không đổi alias trong kho.
        """
        prev = self.state.get_routing().previous_version
        if prev is None:
            raise RolloutError(
                "Chưa có version nào phục vụ trước bản hiện tại để quay lại"
            )
        log.info("deploy.rollback", "Quay lại version phục vụ trước đó", version=prev)
        return self.deploy(version=prev, strategy=strategy)

    # ================= các bước =================
    def _result(
        self, ok: bool, version: int | None, deploy_id: str | None, message: str
    ) -> DeployResult:
        """DeployResult của skill này trong project."""
        return DeployResult(
            ok, version, deploy_id, message, self.name, self.cfg.project
        )

    def _lock_ttl(self) -> int:
        """Khóa đủ lâu cho cả lần triển khai dài nhất (canary đủ bước)."""
        ro = self.cfg.rollout
        canary_s = len(ro.canary.steps) * ro.canary.step_interval_s
        return int(ro.health_timeout_s + canary_s + ro.drain_timeout_s + 120)

    def _rollout(
        self,
        version: int,
        digest: str,
        old: dict[str, str] | None,
        strategy: RolloutStrategy,
    ) -> DeployResult:
        """Bật bản mới, kiểm tra, chuyển traffic, tắt bản cũ."""
        deploy_id = f"v{version}-{uuid.uuid4().hex[:6]}"
        old_version = int(old["version"]) if old else None
        state = self.state
        t0 = self.deps.clock()
        with LogManager.bind_context(deploy_id=deploy_id):
            log.info(
                "deploy.start",
                "Bắt đầu triển khai",
                strategy=strategy.value,
                version=version,
                from_version=old_version,
                from_deploy=old["id"] if old else None,
            )
            state.set_rollout(
                deploy_id=deploy_id,
                strategy=strategy.value,
                from_version=old_version,
                to_version=version,
                phase="launch",
                weight=0,
                error=None,
                started_at=state.now_iso(),
                finished_at=None,
            )
            state.add_event(
                "deploy.start",
                deploy_id=deploy_id,
                version=version,
                strategy=strategy.value,
            )
            new = self._new_deploy(deploy_id, version, digest)
            try:
                self._verify(new, version, digest, strategy)
            except RolloutError as e:
                self._abort(new, e)
                return self._result(False, version, deploy_id, str(e))
            except Exception as e:
                self._abort(new, e)
                raise
            self._switch(new, version)
            self.deps.state.register(self.skill)
            if old:
                self._phase("drain")
                self._retire(old)
            state.set_routing(previous_version=old_version)
            state.set_rollout(phase="done", weight=100, finished_at=state.now_iso())
            state.add_event(
                "deploy.done",
                deploy_id=deploy_id,
                version=version,
                from_version=old_version,
            )
            log.info(
                "deploy.done",
                "Triển khai xong",
                version=version,
                from_version=old_version,
                strategy=strategy.value,
                duration_ms=round((self.deps.clock() - t0) * 1000, 1),
            )
            return self._result(True, version, deploy_id, "đã triển khai")

    def _new_deploy(self, deploy_id: str, version: int, digest: str) -> dict[str, str]:
        """Chọn cổng trống, ghi bản ghi deployment (status starting)."""
        state = self.state
        port = self.deps.launcher.free_port(self.deps.state.used_ports())
        url = f"http://127.0.0.1:{port}"
        state.put_deploy(
            deploy_id,
            version=version,
            digest=digest,
            port=port,
            url=url,
            status=DeployStatus.STARTING,
            started_at=state.now_iso(),
        )
        return {"id": deploy_id, "version": str(version), "port": str(port), "url": url}

    def _verify(
        self,
        new: dict[str, str],
        version: int,
        digest: str,
        strategy: RolloutStrategy,
    ) -> None:
        """Bật tiến trình, health, smoke, (canary). Lỗi -> RolloutError."""
        state = self.state
        pid = self.deps.launcher.start(
            self.skill, version, new["id"], int(new["port"]), state.prefix
        )
        new["pid"] = str(pid)
        state.update_deploy(new["id"], pid=new["pid"])
        self._phase("health")
        self.checks.wait_healthy(new, version, digest)
        self._phase("smoke")
        self.checks.smoke(new, version)
        state.update_deploy(new["id"], status=DeployStatus.HEALTHY)
        if strategy == RolloutStrategy.CANARY:
            self._canary(new, version)

    def _canary(self, new: dict[str, str], version: int) -> None:
        """Tăng dần % traffic sang bản mới, theo dõi sau mỗi bước."""
        state = self.state
        state.update_deploy(new["id"], status=DeployStatus.CANARY)
        for weight in self.cfg.rollout.canary.steps:
            if weight >= 100:
                break  # bước 100%: _switch đặt bản mới làm stable
            self._phase("canary", weight=weight)
            state.set_canary(new["id"], new["url"], version, weight)
            state.add_event("deploy.canary.step", deploy_id=new["id"], weight=weight)
            log.info(
                "deploy.canary.step",
                "Chuyển một phần traffic sang bản mới",
                weight=weight,
            )
            self.checks.watch_canary(new, weight)

    def _switch(self, new: dict[str, str], version: int) -> None:
        """Bản mới thành stable, nhận 100% traffic."""
        state = self.state
        self._phase("switch")
        state.set_stable(new["id"], new["url"], version)
        state.update_deploy(
            new["id"], status=DeployStatus.LIVE, live_at=state.now_iso()
        )
        state.add_event(
            "deploy.switch", deploy_id=new["id"], version=version, weight=100
        )
        log.info(
            "deploy.switch", "Đã chuyển 100% traffic sang bản mới", version=version
        )

    def _phase(self, phase: str, **fields: int) -> None:
        """Ghi giai đoạn hiện tại của rollout."""
        self.state.set_rollout(phase=phase, **fields)

    # ---------- thu dọn ----------
    def _abort(self, new: dict[str, str], err: BaseException) -> None:
        """Bản mới hỏng: rút khỏi canary, tắt, đánh dấu failed; stable giữ nguyên."""
        state = self.state
        routing = state.get_routing()
        if routing.canary and routing.canary.deploy_id == new["id"]:
            state.set_canary(None, None, None, 0)
        pid = int(new["pid"]) if new.get("pid") else None
        self.deps.launcher.stop(pid, int(new["port"]))
        message = str(err)[:500]
        state.update_deploy(
            new["id"],
            status=DeployStatus.FAILED,
            error=message,
            stopped_at=state.now_iso(),
        )
        phase = state.get_rollout().get("phase")
        state.set_rollout(phase="failed", error=message, finished_at=state.now_iso())
        state.add_event(
            "deploy.failed", deploy_id=new["id"], phase=phase, error=message[:200]
        )
        if isinstance(err, RolloutError):
            log.error(
                "deploy.failed",
                "Triển khai thất bại, giữ nguyên bản đang phục vụ",
                phase=phase,
                error=str(err),
            )
        else:
            log.exception(
                "deploy.failed",
                "Lỗi không lường trước, giữ nguyên bản đang phục vụ",
                phase=phase,
            )

    def _retire(self, old: dict[str, str]) -> None:
        """Bản cũ đã ra khỏi routing: chờ request đang chạy xong rồi tắt."""
        state, traffic = self.state, self.state.traffic
        state.update_deploy(old["id"], status=DeployStatus.DRAINING)
        self.deps.sleep(SWITCH_GRACE_S)
        deadline = self.deps.clock() + self.cfg.rollout.drain_timeout_s
        while (
            left := traffic.inflight(old["id"])
        ) > 0 and self.deps.clock() < deadline:
            self.deps.sleep(0.2)
        if left:
            log.warning(
                "deploy.drain.timeout",
                "Hết thời gian chờ, vẫn còn request đang chạy",
                inflight=left,
            )
        pid = int(old["pid"]) if old.get("pid") else None
        stopped = self.deps.launcher.stop(pid, int(old["port"]))
        state.update_deploy(
            old["id"], status=DeployStatus.STOPPED, stopped_at=state.now_iso()
        )
        state.add_event("deploy.stop", deploy_id=old["id"], version=old.get("version"))
        log.info(
            "deploy.stop",
            "Đã tắt API cũ",
            old_deploy=old["id"],
            old_version=old.get("version"),
            inflight_left=left,
            stopped=stopped,
        )
