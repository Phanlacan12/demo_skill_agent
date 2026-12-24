"""Chạy skill đối soát của một version trên goldset, như `doisoat.py code` của skill
gốc.

    python chay_skill.py --skill skills/v2/doi-soat-yeu-cau
    python chay_skill.py --skill skills/v2/doi-soat-yeu-cau --model claude-cli:sonnet \
        --workers 4
    python chay_skill.py --skill skills/v2/doi-soat-yeu-cau --limit 20   # thử một phần

Gọi match_code (scripts/doisoat.py CỦA version đó) cho cả lô yêu cầu trong goldset:
mỗi yêu cầu một lời gọi LLM, `--workers` lời gọi chạy song song, có lượt kiểm tra
ngược cho các ca Khớp / Khớp một phần. Kết quả ghi vào

    <agent.options.runs_dir>/<model>-<mã băm doisoat.py + ds.py>/srs_code.json

Bước eval của skillops (agent.model = replay:<model>) chỉ phát lại file này, không
gọi LLM: eval lại bao nhiêu lần, cho v1 hay v2, cũng không tốn thêm quota. Lời gọi
được cache trong agent.options.cache_dir: chạy lại chỉ gọi phần còn thiếu.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from dataclasses import replace
from pathlib import Path
from typing import Protocol, runtime_checkable

from skillops.agent import AgentFactory
from skillops.config import ConfigLoader

HERE = Path(__file__).resolve().parent


@runtime_checkable
class GoldsetRunner(Protocol):
    """Phần agent riêng của skill đối soát (agent.class) mà script này dùng."""

    def run_file(self, model: str) -> Path:
        """Tệp kết quả của lượt chạy bằng `model`."""

    def run_skill(self, reqs: list[dict], workers: int = 4) -> list[dict]:
        """Chạy skill cho cả lô yêu cầu, `workers` lời gọi song song."""

    def scripts_hash(self, model: str = "") -> str:
        """Dấu vân tay của scripts/ (ghi kèm kết quả)."""


def main() -> int:
    """Đọc tham số, chạy skill, ghi srs_code.json; mã thoát 0 nếu thành công."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument(
        "--skill", required=True, help="thư mục version, vd skills/v2/doi-soat-yeu-cau"
    )
    ap.add_argument("--config", default=str(HERE / "skillops.yaml"))
    ap.add_argument(
        "--model",
        default="claude-cli:sonnet",
        help="model chạy thật (không phải replay/offline)",
    )
    ap.add_argument(
        "--workers",
        type=int,
        default=4,
        help="số lời gọi LLM song song (như --workers của skill gốc)",
    )
    ap.add_argument(
        "--limit",
        type=int,
        default=0,
        help="chỉ chạy N yêu cầu đầu của goldset (0: tất cả)",
    )
    args = ap.parse_args()
    if args.model == "offline" or args.model.startswith("replay:"):
        ap.error("--model phải là model chạy thật, vd claude-cli:sonnet")

    cfg = ConfigLoader().load(args.config)
    agent_cfg = replace(cfg.agent, model=args.model)
    skill_dir = Path(args.skill).resolve()
    agent = AgentFactory().build(skill_dir, agent_cfg, cfg.root)
    if not isinstance(agent, GoldsetRunner):
        ap.error(
            f"agent.class của {skill_dir} ({type(agent).__name__}) "
            "không có run_file / run_skill / scripts_hash"
        )

    reqs = [
        json.loads(json.loads(line)[cfg.eval.input_field])
        for line in cfg.dataset_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    if args.limit:
        reqs = reqs[: args.limit]
    out = agent.run_file(args.model)
    print(
        f"Chạy {len(reqs)} yêu cầu bằng {args.model}, {args.workers} luồng -> {out}",
        file=sys.stderr,
    )

    t0 = time.monotonic()
    rows = agent.run_skill(reqs, args.workers)
    elapsed = time.monotonic() - t0
    cost = getattr(getattr(agent, "llm", None), "total_cost_usd", None)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        json.dumps(
            {
                "model": args.model,
                "skill_dir": str(skill_dir),
                "scripts_hash": agent.scripts_hash(),
                "goldset": str(cfg.dataset_path),
                "requirements": len(reqs),
                "workers": args.workers,
                "elapsed_s": round(elapsed, 1),
                "cost_usd": cost,
                "rows": rows,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    counts = dict(Counter(r["status"] for r in rows))
    print(
        f"Xong {len(rows)} yêu cầu trong {elapsed:.0f}s, "
        f"chi phí lời gọi mới: {cost} USD, {counts}",
        file=sys.stderr,
    )
    print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
