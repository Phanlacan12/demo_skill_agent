"""Các bước kiểm tra bản mới trước khi (và trong lúc) nhận traffic.

wait_healthy  chờ /health trả đúng version + digest như trong Skill Registry
              (bản đã chấm = bản chạy) và đúng deployment_id
smoke         gọi thử route gọi skill với vài câu đầu của goldset
watch_canary  trong mỗi bước canary: tiến trình còn sống, tỉ lệ lỗi dưới ngưỡng
probe         hỏi /health một bản đang chạy (dùng cho status)
"""

from __future__ import annotations

from typing import Any

import httpx

from skillops.config import SkillOpsConfig
from skillops.deploy.deps import DeployDeps
from skillops.utils import LogManager

log = LogManager().get_logger(__name__)

POLL_S = 0.5
SMOKE_FALLBACK_TEXT = "ping"


class RolloutError(RuntimeError):
    """Bản mới không đạt một bước kiểm tra; bản cũ vẫn phục vụ."""


class RolloutChecks:
    """Kiểm tra một deployment (dict của StateStore: id, version, url, port, pid).

    Thuộc về Deployer, dùng chung phụ thuộc của nó.
    """

    def __init__(self, cfg: SkillOpsConfig, deps: DeployDeps) -> None:
        """cfg.deploy: ngưỡng thời gian, số câu smoke, ngưỡng canary."""
        self.cfg = cfg
        self.deps = deps

    # ---------- health ----------
    def wait_healthy(self, new: dict[str, str], version: int, digest: str) -> None:
        """Chờ /health của bản mới, tối đa deploy.health_timeout_s."""
        timeout = self.cfg.deploy.health_timeout_s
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
        """/health phải là đúng tiến trình, đúng version và digest."""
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
        log_dir = self.cfg.resolve(self.cfg.deploy.log_dir)
        return self.cfg.relpath(log_dir / f"{new['id']}.log")

    # ---------- smoke test ----------
    def smoke_texts(self) -> list[str]:
        """deploy.smoke_samples câu đầu của goldset (không đọc được: một câu mẫu)."""
        from skillops.evaluation.dataset import GoldsetLoader

        try:
            cases = GoldsetLoader().load(
                self.cfg.dataset_path, self.cfg.eval.input_field, expected_field=None
            )
        except (OSError, ValueError):
            log.warning(
                "deploy.smoke.no_goldset",
                "Không đọc được goldset, smoke test bằng một câu mẫu",
                dataset=str(self.cfg.eval.dataset),
            )
            return [SMOKE_FALLBACK_TEXT]
        return [c.inputs for c in cases[: self.cfg.deploy.smoke_samples]]

    def smoke(self, new: dict[str, str], version: int) -> None:
        """Gọi thẳng route gọi skill của bản mới (không qua gateway)."""
        from skillops.api import SkillAPIFactory

        api_cls = SkillAPIFactory().load_class(self.cfg)
        texts = self.smoke_texts()
        for i, text in enumerate(texts, 1):
            body = api_cls.smoke_request(self.cfg, text)
            try:
                r = self.deps.http.post(f"{new['url']}{api_cls.invoke_path}", json=body)
            except httpx.TransportError as e:
                raise RolloutError(
                    f"Smoke test câu {i}: lỗi kết nối {type(e).__name__}"
                ) from e
            content_type = r.headers.get("content-type", "")
            out = r.json() if content_type.startswith("application/json") else None
            served = (
                out.get("skill_version", version) if isinstance(out, dict) else None
            )
            if r.status_code != 200 or served != version:
                raise RolloutError(
                    f"Smoke test câu {i} không đạt: HTTP {r.status_code} "
                    f"{str(out)[:200]}"
                )
        log.info("deploy.smoke.ok", "Smoke test đạt", samples=len(texts))

    # ---------- canary ----------
    def watch_canary(self, new: dict[str, str], weight: int) -> None:
        """Theo dõi trong deploy.canary.step_interval_s.

        Tiến trình chết hoặc tỉ lệ lỗi vượt ngưỡng (khi đã đủ request) -> dừng ngay.
        """
        dep = self.cfg.deploy
        deadline = self.deps.clock() + dep.canary.step_interval_s
        while True:
            if not self.deps.launcher.is_running(int(new["pid"])):
                raise RolloutError(f"Bản canary đã thoát ở mức {weight}%")
            req, err = self.deps.state.traffic.counts(new["id"])
            if req >= dep.canary.min_requests and err / req > dep.canary.max_error_rate:
                raise RolloutError(
                    f"Canary {weight}%: tỉ lệ lỗi {err}/{req} = {err / req:.1%} "
                    f"> {dep.canary.max_error_rate:.1%}"
                )
            if self.deps.clock() >= deadline:
                break
            left = max(0.0, deadline - self.deps.clock())
            self.deps.sleep(min(POLL_S * 2, left))
        if req < dep.canary.min_requests:
            log.warning(
                "deploy.canary.low_traffic",
                "Ít request qua canary, chưa đủ để đánh giá tỉ lệ lỗi",
                weight=weight,
                requests=req,
                min_requests=dep.canary.min_requests,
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
    def probe(self, d: dict[str, str]) -> dict[str, Any]:
        """Hỏi /health một deployment: {"ok", "version", "digest"} hoặc {"error"}."""
        try:
            r = self.deps.http.get(f"{d['url']}/health", timeout=3)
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
