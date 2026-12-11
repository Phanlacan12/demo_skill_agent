"""Triển khai bản @prod mới không gián đoạn: dựng API mới → kiểm tra → chuyển traffic → tắt API cũ.

    launch      bật tiến trình API mới, ghim đúng version (skillops/launcher.py)
    health      chờ /health trả đúng version + digest như trong Skill Registry (bản đã chấm = bản chạy)
    smoke       gọi thử /v1/classify vài câu trong goldset
    switch      bluegreen: chuyển 100% một lần | canary: tăng dần theo CANARY_STEPS, lỗi vượt ngưỡng thì rút lại
    drain       rút bản cũ khỏi routing, chờ request đang chạy qua gateway về 0 (tối đa DRAIN_TIMEOUT_S)
    stop        tắt tiến trình API cũ

Hỏng ở launch/health/smoke/canary: tắt bản mới, routing GIỮ NGUYÊN, bản cũ tiếp tục phục vụ.
Mọi trạng thái nằm trong Redis (skillops/state.py) để `status`, gateway và lần triển khai sau cùng đọc.
"""

import json
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import httpx

from skillops.config import BLUEGREEN, CANARY, ROLLOUT_STRATEGIES, Settings
from skillops.launcher import ProcessLauncher
from skillops.registry import SkillRegistry
from skillops.state import (
    ACTIVE_STATUSES,
)
from skillops.state import CANARY as CANARY_STATUS
from skillops.state import DRAINING, FAILED, HEALTHY, LIVE, STARTING, STOPPED, StateStore, now_iso
from skillops.utils import Singleton, bind_context, get_logger

log = get_logger(__name__)

SMOKE_FALLBACK_TEXT = "Báo cáo sự cố phần mềm eOffice không gửi được văn bản"
SWITCH_GRACE_S = 1.0  # chờ sau khi đổi routing: request gateway vừa chọn bản cũ kịp tăng bộ đếm inflight
POLL_S = 0.5


class RolloutError(RuntimeError):
    """Bản mới không đạt một bước kiểm tra; bản cũ vẫn phục vụ."""


@dataclass(frozen=True)
class DeployResult:
    ok: bool
    version: int | None
    deploy_id: str | None
    message: str

    def as_dict(self) -> dict:
        return {"ok": self.ok, "version": self.version, "deploy_id": self.deploy_id, "message": self.message}


class Deployer(metaclass=Singleton):
    """Singleton. Các phụ thuộc truyền vào được để test (Redis giả, launcher giả, HTTP giả, đồng hồ giả)."""

    def __init__(  # pylint: disable=too-many-arguments
        self,
        *,
        state: StateStore | None = None,
        registry: SkillRegistry | None = None,
        launcher: ProcessLauncher | None = None,
        http: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.settings = Settings()
        self.state = state or StateStore()
        self.registry = registry or SkillRegistry()
        self.launcher = launcher or ProcessLauncher()
        self.http = http or httpx.Client(timeout=httpx.Timeout(30, connect=2))
        self.sleep = sleep
        self.clock = clock

    # ================= triển khai =================
    def deploy(self, version: int | None = None, strategy: str | None = None) -> DeployResult:
        strategy = (strategy or self.settings.rollout_strategy).lower()
        if strategy not in ROLLOUT_STRATEGIES:
            raise ValueError(f"strategy={strategy!r}, chỉ nhận: {', '.join(ROLLOUT_STRATEGIES)}")
        target = self.registry.get(version) if version is not None else self.registry.get_by_alias()
        if target is None:
            raise RolloutError(f"Chưa có version nào mang {self.registry.uri()}; chạy promote trước")
        target_version = int(target.version)

        with self.state.rollout_lock(self._lock_ttl()), bind_context(rollout_version=target_version):
            routing = self.state.get_routing()
            old = self.state.get_deploy(routing.stable.deploy_id) if routing.stable else None
            old_ok = bool(self._probe(old)["ok"]) if old else False
            if old and old_ok and int(old["version"]) == target_version:
                log.info("deploy.skip", "Bản này đang phục vụ rồi, không làm gì", deploy_id=old["id"])
                return DeployResult(True, target_version, old["id"], "đang phục vụ sẵn")
            effective = strategy
            if strategy == CANARY and not old_ok:
                # chưa có bản cũ, hoặc bản cũ đã chết: chia traffic với nó chỉ sinh lỗi, chuyển thẳng
                log.warning("deploy.canary.skipped", "Không có bản stable khỏe để chạy canary, chuyển thẳng 100%")
                effective = BLUEGREEN
            return self._rollout(target_version, target.digest or "", old, effective)

    def rollback(self, strategy: str | None = None) -> DeployResult:
        """Dựng lại version phục vụ trước đó (bản cũ đã tắt nên phải dựng lại) theo cùng quy trình kiểm tra."""
        prev = self.state.get_routing().previous_version
        if prev is None:
            raise RolloutError("Chưa có version nào phục vụ trước bản hiện tại để quay lại")
        log.info("deploy.rollback", "Quay lại version phục vụ trước đó", version=prev)
        return self.deploy(version=prev, strategy=strategy)

    def _lock_ttl(self) -> int:
        s = self.settings
        canary_s = len(s.canary_steps) * s.canary_step_interval_s
        return int(s.deploy_health_timeout_s + canary_s + s.drain_timeout_s + 120)

    def _rollout(self, version: int, digest: str, old: dict | None, strategy: str) -> DeployResult:
        deploy_id = f"v{version}-{uuid.uuid4().hex[:6]}"
        old_version = int(old["version"]) if old else None
        t0 = self.clock()
        with bind_context(deploy_id=deploy_id):
            log.info(
                "deploy.start",
                "Bắt đầu triển khai",
                strategy=strategy,
                version=version,
                from_version=old_version,
                from_deploy=old["id"] if old else None,
            )
            self.state.set_rollout(
                deploy_id=deploy_id,
                strategy=strategy,
                from_version=old_version,
                to_version=version,
                phase="launch",
                weight=0,
                error=None,
                started_at=now_iso(),
                finished_at=None,
            )
            self.state.add_event("deploy.start", deploy_id=deploy_id, version=version, strategy=strategy)

            used = {int(d["port"]) for d in self.state.list_deploys() if d.get("status") in ACTIVE_STATUSES}
            port = self.launcher.free_port(used)
            url = f"http://127.0.0.1:{port}"
            self.state.put_deploy(
                deploy_id, version=version, digest=digest, port=port, url=url, status=STARTING, started_at=now_iso()
            )
            new = {"id": deploy_id, "version": str(version), "port": str(port), "url": url}
            try:
                new["pid"] = str(self.launcher.start(version, deploy_id, port))
                self.state.update_deploy(deploy_id, pid=new["pid"])
                self._phase("health")
                self._wait_healthy(new, version, digest)
                self._phase("smoke")
                self._smoke(new, version)
                self.state.update_deploy(deploy_id, status=HEALTHY)
                if strategy == CANARY:
                    self._canary(new, version)
            except Exception as e:  # pylint: disable=broad-exception-caught  # mọi lỗi trước khi chuyển: rút bản mới
                self._abort(new, e)
                if isinstance(e, RolloutError):
                    return DeployResult(False, version, deploy_id, str(e))
                raise

            self._phase("switch")
            self.state.set_stable(deploy_id, url, version)
            self.state.update_deploy(deploy_id, status=LIVE, live_at=now_iso())
            self.state.add_event("deploy.switch", deploy_id=deploy_id, version=version, weight=100)
            log.info("deploy.switch", "Đã chuyển 100% traffic sang bản mới", version=version)

            if old:
                self._phase("drain")
                self._retire(old)
            self.state.set_routing(previous_version=old_version)
            self.state.set_rollout(phase="done", weight=100, finished_at=now_iso())
            self.state.add_event("deploy.done", deploy_id=deploy_id, version=version, from_version=old_version)
            log.info(
                "deploy.done",
                "Triển khai xong",
                version=version,
                from_version=old_version,
                strategy=strategy,
                duration_ms=round((self.clock() - t0) * 1000, 1),
            )
            return DeployResult(True, version, deploy_id, "đã triển khai")

    def _phase(self, phase: str, **fields: int) -> None:
        self.state.set_rollout(phase=phase, **fields)

    # ---------- kiểm tra bản mới ----------
    def _wait_healthy(self, new: dict, version: int, digest: str) -> None:
        deadline = self.clock() + self.settings.deploy_health_timeout_s
        last_error = "chưa trả lời"
        while self.clock() < deadline:
            if not self.launcher.is_running(int(new["pid"])):
                raise RolloutError(f"Tiến trình API mới đã thoát, xem logs/{new['id']}.log")
            try:
                r = self.http.get(f"{new['url']}/health", timeout=5)
            except httpx.TransportError as e:
                last_error = type(e).__name__
            else:
                if r.status_code == 200:
                    h = r.json()
                    if h.get("deployment_id") != new["id"]:
                        raise RolloutError(f"Cổng {new['port']} đang là tiến trình khác ({h.get('deployment_id')})")
                    if h.get("version") != version or (digest and h.get("digest") != digest):
                        raise RolloutError(
                            f"API mới phục vụ version={h.get('version')} digest={str(h.get('digest'))[:12]}, "
                            f"kỳ vọng version={version} digest={digest[:12]}"
                        )
                    log.info("deploy.health.ok", "API mới đã sẵn sàng", version=version, digest=digest[:12])
                    return
                last_error = f"HTTP {r.status_code}"
            self.sleep(POLL_S)
        raise RolloutError(
            f"API mới không sẵn sàng sau {self.settings.deploy_health_timeout_s:g}s ({last_error}), "
            f"xem logs/{new['id']}.log"
        )

    def _smoke_texts(self) -> list[str]:
        path = self.settings.root / "data" / "eval.jsonl"
        texts: list[str] = []
        if path.is_file():
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.strip() and len(texts) < self.settings.smoke_samples:
                    texts.append(json.loads(line)["text"])
        return texts or [SMOKE_FALLBACK_TEXT]

    def _smoke(self, new: dict, version: int) -> None:
        texts = self._smoke_texts()
        for i, text in enumerate(texts, 1):
            try:
                r = self.http.post(f"{new['url']}/v1/classify", json={"text": text})
            except httpx.TransportError as e:
                raise RolloutError(f"Smoke test câu {i}: lỗi kết nối {type(e).__name__}") from e
            body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
            if r.status_code != 200 or not body.get("don_vi") or body.get("skill_version") != version:
                raise RolloutError(f"Smoke test câu {i} không đạt: HTTP {r.status_code} {str(body)[:200]}")
        log.info("deploy.smoke.ok", "Smoke test đạt", samples=len(texts))

    # ---------- canary ----------
    def _canary(self, new: dict, version: int) -> None:
        s = self.settings
        self.state.update_deploy(new["id"], status=CANARY_STATUS)
        for weight in s.canary_steps:
            if weight >= 100:
                break  # bước 100%: caller đặt bản mới làm stable
            self._phase("canary", weight=weight)
            self.state.set_canary(new["id"], new["url"], version, weight)
            self.state.add_event("deploy.canary.step", deploy_id=new["id"], weight=weight)
            log.info("deploy.canary.step", "Chuyển một phần traffic sang bản mới", weight=weight)
            self._watch_canary(new, weight)

    def _watch_canary(self, new: dict, weight: int) -> None:
        """Theo dõi trong CANARY_STEP_INTERVAL_S: tiến trình chết hoặc tỉ lệ lỗi vượt ngưỡng thì dừng ngay."""
        s = self.settings
        deadline = self.clock() + s.canary_step_interval_s
        while True:
            if not self.launcher.is_running(int(new["pid"])):
                raise RolloutError(f"Bản canary đã thoát ở mức {weight}%")
            req, err = self.state.counts(new["id"])
            if req >= s.canary_min_requests and err / req > s.canary_max_error_rate:
                raise RolloutError(
                    f"Canary {weight}%: tỉ lệ lỗi {err}/{req} = {err / req:.1%} > {s.canary_max_error_rate:.1%}"
                )
            if self.clock() >= deadline:
                break
            self.sleep(min(POLL_S * 2, max(0.0, deadline - self.clock())))
        if req < s.canary_min_requests:
            log.warning(
                "deploy.canary.low_traffic",
                "Ít request qua canary, chưa đủ để đánh giá tỉ lệ lỗi",
                weight=weight,
                requests=req,
                min_requests=s.canary_min_requests,
            )
        else:
            log.info("deploy.canary.ok", "Bước canary đạt", weight=weight, requests=req, errors=err)

    # ---------- thu dọn ----------
    def _abort(self, new: dict, err: BaseException) -> None:
        """Bản mới hỏng: rút khỏi canary (nếu có), tắt, đánh dấu failed. Bản stable không bị đụng tới."""
        routing = self.state.get_routing()
        if routing.canary and routing.canary.deploy_id == new["id"]:
            self.state.set_canary(None, None, None, 0)
        pid = int(new["pid"]) if new.get("pid") else None
        self.launcher.stop(pid, int(new["port"]))
        self.state.update_deploy(new["id"], status=FAILED, error=str(err)[:500], stopped_at=now_iso())
        phase = self.state.get_rollout().get("phase")
        self.state.set_rollout(phase="failed", error=str(err)[:500], finished_at=now_iso())
        self.state.add_event("deploy.failed", deploy_id=new["id"], phase=phase, error=str(err)[:200])
        if isinstance(err, RolloutError):
            log.error("deploy.failed", "Triển khai thất bại, giữ nguyên bản đang phục vụ", phase=phase, error=str(err))
        else:
            log.exception("deploy.failed", "Lỗi không lường trước, giữ nguyên bản đang phục vụ", phase=phase)

    def _retire(self, old: dict) -> None:
        """Bản cũ đã ra khỏi routing: chờ request đang chạy xong rồi tắt."""
        self.state.update_deploy(old["id"], status=DRAINING)
        self.sleep(SWITCH_GRACE_S)
        deadline = self.clock() + self.settings.drain_timeout_s
        while (left := self.state.inflight(old["id"])) > 0 and self.clock() < deadline:
            self.sleep(0.2)
        if left:
            log.warning("deploy.drain.timeout", "Hết thời gian chờ, vẫn còn request đang chạy", inflight=left)
        stopped = self.launcher.stop(int(old["pid"]) if old.get("pid") else None, int(old["port"]))
        self.state.update_deploy(old["id"], status=STOPPED, stopped_at=now_iso())
        self.state.add_event("deploy.stop", deploy_id=old["id"], version=old.get("version"))
        log.info(
            "deploy.stop",
            "Đã tắt API cũ",
            old_deploy=old["id"],
            old_version=old.get("version"),
            inflight_left=left,
            stopped=stopped,
        )

    def undeploy_all(self) -> list[str]:
        """Tắt mọi API đang chạy và xóa routing (dọn dẹp sau demo)."""
        with self.state.rollout_lock(60):
            stopped = []
            self.state.set_routing(
                stable=None, stable_url=None, stable_version=None, canary=None, canary_url=None, canary_weight=0
            )
            for d in self.state.list_deploys():
                if d.get("status") in ACTIVE_STATUSES:
                    self.launcher.stop(int(d["pid"]) if d.get("pid") else None, int(d["port"]))
                    self.state.update_deploy(d["id"], status=STOPPED, stopped_at=now_iso())
                    stopped.append(d["id"])
            self.state.add_event("deploy.undeploy", stopped=",".join(stopped))
            log.info("deploy.undeploy", "Đã tắt mọi API", stopped=stopped)
            return stopped

    # ================= trạng thái =================
    def _probe(self, d: dict) -> dict:
        try:
            r = self.http.get(f"{d['url']}/health", timeout=3)
        except httpx.TransportError as e:
            return {"ok": False, "error": type(e).__name__}
        if r.status_code != 200:
            return {"ok": False, "error": f"HTTP {r.status_code}"}
        h = r.json()
        ok = h.get("deployment_id") == d["id"] and str(h.get("version")) == str(d.get("version"))
        return {"ok": ok, "version": h.get("version"), "digest": str(h.get("digest", ""))[:12]} | (
            {} if ok else {"error": f"cổng đang phục vụ {h.get('deployment_id')} v{h.get('version')}"}
        )

    def status(self, history: int = 5) -> dict:
        """Ảnh chụp trạng thái service: routing, các API đang chạy (kèm kiểm tra sống thật), rollout, cảnh báo."""
        routing = self.state.get_routing()
        try:
            prod = self.registry.get_by_alias()
            prod_version = int(prod.version) if prod else None
        except Exception:  # pylint: disable=broad-exception-caught  # MLflow tắt vẫn xem được trạng thái service
            log.warning("status.registry.unreachable", "Không hỏi được Skill Registry")
            prod_version = None

        deploys: list[dict[str, Any]] = []
        past: list[dict[str, Any]] = []
        for d in self.state.list_deploys():
            if d.get("status") in ACTIVE_STATUSES:
                pid = int(d["pid"]) if d.get("pid") else None
                deploys.append(
                    {
                        **{k: d.get(k) for k in ("id", "version", "status", "url", "pid", "started_at", "live_at")},
                        "process_running": self.launcher.is_running(pid),
                        "last_heartbeat": self.state.last_heartbeat(d["id"]),
                        "inflight": self.state.inflight(d["id"]),
                        "requests_errors": self.state.counts(d["id"]),
                        "health": self._probe(d),
                    }
                )
            else:
                past.append({k: d.get(k) for k in ("id", "version", "status", "stopped_at", "error") if d.get(k)})

        warnings = []
        by_id = {d["id"]: d for d in deploys}
        if routing.stable is None:
            warnings.append("Chưa có bản nào nhận traffic: chạy `python pipeline.py deploy`")
        elif not by_id.get(routing.stable.deploy_id, {}).get("health", {}).get("ok"):
            warnings.append(f"Bản stable {routing.stable.deploy_id} không trả lời /health")
        if routing.stable and prod_version is not None and routing.stable.version != prod_version:
            warnings.append(
                f"@{self.settings.skill_alias} là v{prod_version} nhưng đang phục vụ v{routing.stable.version}: "
                "chạy `python pipeline.py deploy` (hoặc đây là rollback có chủ đích)"
            )
        for d in deploys:
            if d["status"] in (LIVE, CANARY_STATUS) and not d["last_heartbeat"]:
                warnings.append(f"{d['id']} không còn gửi heartbeat")
        if (holder := self.state.lock_holder()) is not None:
            warnings.append(f"Đang có lần triển khai chạy ({holder})")

        return {
            "skill": self.registry.uri(),
            "prod_version": prod_version,
            "routing": routing.as_dict(),
            "rollout": self.state.get_rollout() or None,
            "deployments": deploys,
            "history": past[-history:],
            "warnings": warnings,
        }
