"""Các bước kiểm tra bản mới trước khi (và trong lúc) nhận traffic.

wait_healthy  chờ /health {status: UP} đúng version + digest như trong Skill
              Registry (bản đã chấm = bản chạy) và đúng deployment_id
card          card A2A của bản mới hợp lệ theo hợp đồng, đúng agentCode@agentVersion
smoke         chạy thử lệnh mẫu skills.<tên>.a2a.smoke_commands qua nền tảng giả
              (skillops.a2a.smoke): COMPLETED, result đúng schema
watch_canary  trong mỗi bước canary: tiến trình còn sống, tỉ lệ lỗi dưới ngưỡng
probe         hỏi /health một bản đang chạy (dùng cho status)
"""

from __future__ import annotations

from typing import Any

import httpx

from skillops.a2a.card import AgentCard
from skillops.a2a.schema import ContractSchema
from skillops.deploy.deps import DeployDeps
from skillops.deploy.project import ProjectConfig
from skillops.deploy.state import RolloutError, SkillState
from skillops.utils import LogManager

log = LogManager().get_logger(__name__)

POLL_S = 0.5

__all__ = ["RolloutChecks", "RolloutError"]


class RolloutChecks:
    """Kiểm tra deployment của một skill (dict của SkillState: id, version, url...).

    Thuộc về Deployer, dùng chung phụ thuộc của nó.
    """

    def __init__(
        self,
        cfg: ProjectConfig,
        deps: DeployDeps,
        name: str,
        state: SkillState,
    ) -> None:
        """cfg.rollout: ngưỡng; name: skill (cách đóng gói trong cfg.skills)."""
        self.cfg = cfg
        self.deps = deps
        self.name = name
        self.serve = cfg.serve_config(name)
        self.state = state

    # ---------- health ----------
    def wait_healthy(self, new: dict[str, str], version: int, digest: str) -> None:
        """Chờ /health của bản mới, tối đa rollout.health_timeout_s."""
        timeout = self.cfg.rollout.health_timeout_s
        deadline = self.deps.clock() + timeout
        last_error = "chưa trả lời"
        while self.deps.clock() < deadline:
            if not self.deps.launcher.is_running(int(new["pid"])):
                raise RolloutError(
                    f"Tiến trình API mới đã thoát, xem {self._log_hint(new)}"
                )
            try:
                r = self.deps.http.get(f"{new['url']}/health", timeout=5)
            except httpx.TransportError as e:
                last_error = type(e).__name__
            else:
                if r.status_code == 200:
                    self._check_health(new, version, digest, r.json())
                    log.info(
                        "deploy.health.ok",
                        "API mới đã sẵn sàng",
                        version=version,
                        digest=digest[:12],
                    )
                    return
                last_error = f"HTTP {r.status_code}"
            self.deps.sleep(POLL_S)
        raise RolloutError(
            f"API mới không sẵn sàng sau {timeout:g}s ({last_error}), "
            f"xem {self._log_hint(new)}"
        )

    @staticmethod
    def _check_health(
        new: dict[str, str], version: int, digest: str, body: dict[str, Any]
    ) -> None:
        """/health phải là A0 {status: UP}, đúng tiến trình, version và digest."""
        if body.get("status") != "UP":
            raise RolloutError(f"/health của bản mới không UP: {str(body)[:200]}")
        if body.get("deployment_id") != new["id"]:
            raise RolloutError(
                f"Cổng {new['port']} đang là tiến trình khác "
                f"({body.get('deployment_id')})"
            )
        if body.get("version") != version or (digest and body.get("digest") != digest):
            raise RolloutError(
                f"API mới phục vụ version={body.get('version')} "
                f"digest={str(body.get('digest'))[:12]}, "
                f"kỳ vọng version={version} digest={digest[:12]}"
            )

    def _log_hint(self, new: dict[str, str]) -> str:
        """Đường dẫn file log của tiến trình (để báo lỗi)."""
        return self.cfg.relpath(self.deps.launcher.log_file(new["id"]))

    # ---------- card + smoke test ----------
    def card(self, new: dict[str, str]) -> AgentCard:
        """Card của bản mới: hợp lệ theo hợp đồng, đúng định danh của project."""
        try:
            r = self.deps.http.get(f"{new['url']}/.well-known/agent-card.json")
        except httpx.TransportError as e:
            raise RolloutError(f"Không đọc được card: {type(e).__name__}") from e
        if r.status_code != 200:
            raise RolloutError(f"Card của bản mới: HTTP {r.status_code}")
        body = r.json()
        if errors := ContractSchema().errors("AgentCard", body):
            raise RolloutError("Card sai hợp đồng A2A: " + "; ".join(errors[:3]))
        card = AgentCard(body)
        a2a = self.serve.a2a
        if (card.code, card.version) != (a2a.agent_code, a2a.agent_version):
            raise RolloutError(
                f"Card là {card.code}@{card.version}, project khai {a2a.group}"
            )
        return card

    def smoke(self, new: dict[str, str]) -> None:
        """Chạy thử lệnh mẫu thẳng vào bản mới (chưa qua gateway)."""
        from skillops.a2a.smoke import SmokeError, SmokeRunner

        a2a = self.serve.a2a
        if not a2a.smoke_commands:
            log.warning(
                "deploy.smoke.none",
                "Không có skills.<tên>.a2a.smoke_commands: chỉ kiểm health + card",
            )
            return
        runner = SmokeRunner(a2a, self.cfg.root, self.deps.http)
        limit = self.cfg.rollout.smoke_samples
        try:
            done = runner.run(new["url"], a2a.smoke_commands[:limit])
        except SmokeError as e:
            raise RolloutError(f"Smoke test không đạt: {e}") from e
        log.info("deploy.smoke.ok", "Smoke test đạt", samples=done)

    # ---------- canary ----------
    def watch_canary(self, new: dict[str, str], weight: int) -> None:
        """Theo dõi trong rollout.canary.step_interval_s.

        Tiến trình chết hoặc tỉ lệ lỗi vượt ngưỡng (khi đã đủ request) -> dừng ngay.
        """
        canary = self.cfg.rollout.canary
        deadline = self.deps.clock() + canary.step_interval_s
        while True:
            if not self.deps.launcher.is_running(int(new["pid"])):
                raise RolloutError(f"Bản canary đã thoát ở mức {weight}%")
            req, err = self.state.traffic.counts(new["id"])
            if req >= canary.min_requests and err / req > canary.max_error_rate:
                raise RolloutError(
                    f"Canary {weight}%: tỉ lệ lỗi {err}/{req} = {err / req:.1%} "
                    f"> {canary.max_error_rate:.1%}"
                )
            if self.deps.clock() >= deadline:
                break
            left = max(0.0, deadline - self.deps.clock())
            self.deps.sleep(min(POLL_S * 2, left))
        if req < canary.min_requests:
            log.warning(
                "deploy.canary.low_traffic",
                "Ít request qua canary, chưa đủ để đánh giá tỉ lệ lỗi",
                weight=weight,
                requests=req,
                min_requests=canary.min_requests,
            )
        else:
            log.info(
                "deploy.canary.ok",
                "Bước canary đạt",
                weight=weight,
                requests=req,
                errors=err,
            )

    # ---------- status ----------
    @staticmethod
    def probe(http: httpx.Client, d: dict[str, str]) -> dict[str, Any]:
        """Hỏi /health một deployment: {"ok", "version", "digest"} hoặc {"error"}."""
        try:
            r = http.get(f"{d['url']}/health", timeout=3)
        except httpx.TransportError as e:
            return {"ok": False, "error": type(e).__name__}
        if r.status_code != 200:
            return {"ok": False, "error": f"HTTP {r.status_code}"}
        h = r.json()
        ok = h.get("deployment_id") == d["id"] and str(h.get("version")) == str(
            d.get("version")
        )
        out = {
            "ok": ok,
            "version": h.get("version"),
            "digest": str(h.get("digest", ""))[:12],
        }
        if not ok:
            out["error"] = (
                f"cổng đang phục vụ {h.get('deployment_id')} v{h.get('version')}"
            )
        return out
