"""Tách urd_context.json thành N batch cho subagent song song.

Usage:
    python split.py <output_dir> [num_batches]     # mặc định 3

Output: <output_dir>/batch_1.json ... batch_N.json
"""

import json
import sys
from pathlib import Path


def split(output_dir: str, num_batches: int = 3):
    out = Path(output_dir)
    ctx = json.loads((out / "urd_context.json").read_text(encoding="utf-8"))
    rules = ctx["rules"]
    total = len(rules)
    num_batches = max(1, min(num_batches, total))
    size, extra = divmod(total, num_batches)

    start = 0
    for i in range(num_batches):
        end = start + size + (1 if i < extra else 0)
        batch = rules[start:end]
        batch_data = {
            "batch": i + 1,
            "total_batches": num_batches,
            "total_rules": total,
            "product_type": ctx.get("product_type", ""),
            "docs_available": ctx.get("docs_available", []),
            "urd_file": ctx.get("urd_file", ""),
            "rule_range": f"{batch[0]['rule_id']} → {batch[-1]['rule_id']}",
            "count": len(batch),
            "rules": batch,
        }
        f = out / f"batch_{i + 1}.json"
        f.write_text(
            json.dumps(batch_data, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(
            f"Batch {i + 1}: {len(batch)} rules ({batch_data['rule_range']}) → {f.name}"
        )
        start = end


def main():
    if len(sys.argv) < 2:
        print("Usage: python split.py <output_dir> [num_batches]")
        sys.exit(1)
    split(sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 3)


if __name__ == "__main__":
    main()
