"""SkillOps CLI trên MLflow Skill Registry: eval local -> register -> eval -> promote -> serve.

    python pipeline.py eval     --skill skills/v3/phan-loai-van-ban   # dev: chấm thư mục local, ghi run
    python pipeline.py register --skill skills/v3/phan-loai-van-ban   # in version (draft)
    python pipeline.py eval     --version <n>                         # pull skills:/<name>/<n> rồi chấm
    python pipeline.py promote  --version <n>                         # exit 1 nếu không lên prod
    python pipeline.py all      --skill skills/v3/phan-loai-van-ban   # register + eval + promote
    python pipeline.py serve                                          # 1 tiến trình, đi theo @prod

    # Triển khai qua gateway, trạng thái trong Redis (README mục B5):
    python pipeline.py gateway                                        # điểm vào cố định cho client (:8000)
    python pipeline.py deploy   [--version <n>] [--strategy bluegreen|canary]  # exit 1 nếu bản mới không đạt
    python pipeline.py status                                         # in JSON trạng thái service
    python pipeline.py rollback                                       # dựng lại version phục vụ trước đó
    python pipeline.py undeploy                                       # tắt mọi API đã deploy

Log ra stderr theo chuẩn trong skillops/utils/log.py; stdout chỉ in kết quả của lệnh
(số version với register, run_id với eval) để script/CI lấy được: V=$(python pipeline.py register ...)
"""

import argparse
import json
import statistics
import sys
import tempfile
import time
from pathlib import Path

# pylint: disable=wrong-import-order,ungrouped-imports
from skillops.config import ROLLOUT_STRATEGIES, Settings  # nạp .env trước khi import mlflow  # isort: skip

import mlflow
import pandas as pd
import yaml

from skillops.registry import SkillRegistry
from skillops.utils import Singleton, bind_context, capture_logs, get_logger, setup_logging

# pylint: enable=wrong-import-order,ungrouped-imports

log = get_logger("pipeline")

GATE = {"accuracy": 0.85, "valid_json_rate": 1.0}


def skill_meta(skill_dir: Path) -> dict:
    front = yaml.safe_load((skill_dir / "SKILL.md").read_text(encoding="utf-8").split("---")[1])
    return {"skill_name": front["name"], "skill_version": str(front.get("metadata", {}).get("version", "0"))}


def gate_failures(score: dict) -> list[str]:
    return [k for k, th in GATE.items() if score[k] < th]


class SkillPipeline(metaclass=Singleton):
    """Singleton: các bước register / eval / promote dùng chung một Settings và một SkillRegistry."""

    def __init__(self, data: str = "data/eval.jsonl"):
        self.settings = Settings()
        self.registry = SkillRegistry()
        self.data = data

    # ---------- eval ----------
    def _evaluate(
        self, skill_dir: Path, *, target: str, run_name: str, params: dict, digest: str, log_source: bool = False
    ) -> tuple[str, dict]:
        """Chấm một thư mục skill trên goldset và LUÔN ghi kết quả thành một run trên MLflow.

        Log của cả lần chấm được đính kèm vào run (artifact logs/eval.log).
        """
        from skillops.agent import SkillAgent

        meta = skill_meta(skill_dir)
        mlflow.set_experiment(self.settings.experiment)
        with (
            mlflow.start_run(run_name=run_name, tags={"eval_target": target}) as r,
            bind_context(run_id=r.info.run_id, skill_uri=params["skill_uri"]),
            capture_logs(Path(tempfile.mkdtemp(prefix="evallog_")) / "eval.log") as log_file,
        ):
            log.info(
                "eval.start",
                "Bắt đầu chấm điểm",
                eval_target=target,
                skill_version=meta["skill_version"],
                eval_data=self.data,
                model=self.settings.skill_model,
            )
            df = pd.read_json(self.settings.root / self.data, lines=True)
            agent = SkillAgent(skill_dir)

            rows = []
            for i, r_ in enumerate(df.itertuples(), 1):
                t0 = time.perf_counter()
                pred = agent.invoke(r_.text)
                row = {
                    "text": r_.text,
                    "label": r_.label,
                    "pred": pred["don_vi"],
                    "ly_do": pred["ly_do"],
                    "valid_json": pred["valid_json"],
                    "correct": pred["don_vi"] == r_.label,
                    "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
                }
                rows.append(row)
                if row["correct"]:
                    log.debug("eval.sample", "Câu đúng", index=i, label=r_.label, latency_ms=row["latency_ms"])
                else:  # goldset không phải dữ liệu người dùng nên ghi đủ nội dung để sửa skill
                    log.warning(
                        "eval.sample.wrong",
                        "Agent trả lời sai",
                        index=i,
                        text=r_.text,
                        label=r_.label,
                        pred=row["pred"],
                        ly_do=row["ly_do"],
                    )
            res = pd.DataFrame(rows)
            metrics = {
                "accuracy": res.correct.mean(),
                "valid_json_rate": res.valid_json.mean(),
                "latency_p50_ms": statistics.median(res.latency_ms),
            }

            mlflow.log_params(
                {
                    **meta,
                    **params,
                    "skill_digest": digest,
                    "eval_data": self.data,
                    "model": self.settings.skill_model,
                    "eval_size": len(res),
                }
            )
            mlflow.log_metrics(metrics)
            mlflow.log_table(res, "eval/results.json")
            if log_source:  # bản local chưa nằm trong kho: lưu kèm nội dung đã chấm
                mlflow.log_artifacts(str(skill_dir), "skill_src")

            failed = gate_failures(metrics)
            log.info(
                "eval.done",
                "Chấm điểm xong" + ("" if not failed else ", chưa đạt ngưỡng gate"),
                **{k: round(v, 4) for k, v in metrics.items()},
                correct=int(res.correct.sum()),
                total=len(res),
                gate_passed=not failed,
                gate_failed=failed or None,
            )
        mlflow.log_artifact(str(log_file), "logs", run_id=r.info.run_id)
        return r.info.run_id, metrics

    def eval_local(self, skill: str) -> str:
        """Luồng dev: chấm thư mục skill đang sửa, chưa đăng ký vào kho."""
        from mlflow.genai.skill_content.digest import compute_tree_digest  # cùng cách tính với Skill Registry

        skill_dir = (self.settings.root / skill).resolve()
        meta = skill_meta(skill_dir)
        run_id, _ = self._evaluate(
            skill_dir,
            target="local",
            run_name=f"{self.registry.name}-local-v{meta['skill_version']}",
            params={"skill_uri": f"local:{skill}", "skill_dir": skill},
            digest=compute_tree_digest(skill_dir),
            log_source=True,
        )
        return run_id

    def eval_version(self, version: int) -> str:
        """Chấm một version trong kho (pull về rồi chấm) và ghi điểm lên version đó cho bước promote."""
        version = int(version)
        sv = self.registry.get(version)
        skill_dir = self.registry.pull(version)
        meta = skill_meta(skill_dir)
        run_id, metrics = self._evaluate(
            skill_dir,
            target="registry",
            run_name=f"{self.registry.name}-r{version}-v{meta['skill_version']}",
            params={"skill_uri": self.registry.uri(version), "skill_registry_version": version},
            digest=sv.digest or "",
        )
        self.registry.set_tags(version, {k: round(v, 4) for k, v in metrics.items()} | {"eval_run_id": run_id})
        return run_id

    # ---------- register / promote ----------
    def register(self, skill: str) -> int:
        skill_dir = (self.settings.root / skill).resolve()
        meta = skill_meta(skill_dir)
        sv = self.registry.register(skill_dir)
        self.registry.set_tags(
            sv.version, {"skill_version": meta["skill_version"], "source_dir": skill, "stage": "candidate"}
        )
        return sv.version

    def promote(self, version: int) -> bool:
        reg, version = self.registry, int(version)
        with bind_context(skill_uri=reg.uri(version)):
            return self._promote(version)

    def _promote(self, version: int) -> bool:
        reg = self.registry
        sv = reg.get(version)
        if not all(k in sv.tags for k in GATE):
            log.error("promote.no_eval", f"Version chưa được chấm, chạy: python pipeline.py eval --version {version}")
            return False
        score = {k: float(sv.tags[k]) for k in GATE}
        if failed := gate_failures(score):
            reg.set_tags(version, {"stage": "rejected"})
            log.warning("promote.rejected", "Không đạt ngưỡng gate, giữ draft", **score, gate_failed=failed, gate=GATE)
            return False

        cur = reg.get_by_alias()
        if cur and float(cur.tags.get("accuracy", 0)) > score["accuracy"]:
            log.warning(
                "promote.kept_current",
                "Điểm thấp hơn bản @prod hiện tại, giữ nguyên",
                accuracy=score["accuracy"],
                prod_version=cur.version,
                prod_accuracy=float(cur.tags.get("accuracy", 0)),
            )
            return False

        if str(sv.status) != "active":
            reg.set_status(version, "active")
        reg.set_alias(version)
        reg.set_tags(version, {"stage": "prod"})
        if cur and cur.version != version:
            reg.set_status(cur.version, "deprecated")
            reg.set_tags(cur.version, {"stage": "archived"})
        log.info(
            "promote.done",
            "Đã đưa version lên prod",
            alias=reg.settings.skill_alias,
            **score,
            previous_version=cur.version if cur else None,
        )
        return True

    def all(self, skill: str) -> bool:
        version = self.register(skill)
        self.eval_version(version)
        return self.promote(version)


def run_deploy_command(a: argparse.Namespace) -> int:
    """Các lệnh triển khai qua gateway. Kết quả in JSON ra stdout; mã thoát 0 = thành công, 1 = không đạt / bị khóa."""
    from skillops.deployer import Deployer, RolloutError
    from skillops.state import RolloutLocked

    d = Deployer()
    try:
        if a.cmd == "status":
            out: dict = d.status()
            code = 0
        elif a.cmd == "undeploy":
            out, code = {"stopped": d.undeploy_all()}, 0
        else:
            res = d.deploy(a.version, a.strategy) if a.cmd == "deploy" else d.rollback(a.strategy)
            out, code = res.as_dict(), 0 if res.ok else 1
    except (RolloutError, RolloutLocked) as e:
        log.error(f"{a.cmd}.refused", str(e))
        out, code = {"ok": False, "message": str(e)}, 1
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return code


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("register", "all"):
        sub.add_parser(name).add_argument("--skill", required=True)
    ev = sub.add_parser("eval").add_mutually_exclusive_group(required=True)
    ev.add_argument("--skill", help="thư mục skill trên máy (luồng dev, chưa đăng ký)")
    ev.add_argument("--version", type=int, help="version trong Skill Registry")
    sub.add_parser("promote").add_argument("--version", type=int, required=True)
    sv = sub.add_parser("serve")
    sv.add_argument("--port", type=int, default=8000)
    sv.add_argument("--host", default="0.0.0.0")
    dp = sub.add_parser("deploy")
    dp.add_argument("--version", type=int, help="mặc định: version đang mang alias @prod")
    dp.add_argument("--strategy", choices=ROLLOUT_STRATEGIES, help="mặc định: ROLLOUT_STRATEGY trong .env")
    sub.add_parser("rollback").add_argument("--strategy", choices=ROLLOUT_STRATEGIES)
    sub.add_parser("status")
    sub.add_parser("undeploy")
    sub.add_parser("gateway").add_argument("--port", type=int, default=None, help="mặc định: GATEWAY_PORT")
    a = ap.parse_args()

    p = SkillPipeline()
    setup_logging(p.settings.log_level, p.settings.log_format)
    log.info("pipeline.start", "", command=a.cmd, **p.settings.as_log_fields())
    try:
        if a.cmd == "register":
            print(p.register(a.skill))
        elif a.cmd == "eval":
            print(p.eval_local(a.skill) if a.skill else p.eval_version(a.version))
        elif a.cmd == "promote":
            sys.exit(0 if p.promote(a.version) else 1)
        elif a.cmd == "all":
            sys.exit(0 if p.all(a.skill) else 1)
        elif a.cmd == "serve":
            import uvicorn

            # log_config=None: uvicorn dùng chung cấu hình log của hệ thống; access log do middleware của API ghi
            uvicorn.run("api:app", host=a.host, port=a.port, log_config=None, access_log=False)
        elif a.cmd == "gateway":
            import uvicorn

            port = a.port or p.settings.gateway_port
            uvicorn.run("gateway:app", host="0.0.0.0", port=port, log_config=None, access_log=False)
        elif a.cmd in ("deploy", "rollback", "status", "undeploy"):
            sys.exit(run_deploy_command(a))
    except Exception:  # pylint: disable=broad-exception-caught  # CLI: mọi lỗi -> log + exit 2
        log.exception("pipeline.failed", "Lệnh thất bại", command=a.cmd)
        sys.exit(2)


if __name__ == "__main__":
    main()
