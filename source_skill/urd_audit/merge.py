"""Gộp response_batch_*.json từ subagent → audit_response.json.

Usage:
    python merge.py <output_dir> [num_batches]     # mặc định 3
"""

import json
import sys
from pathlib import Path


def merge(output_dir: str, num_batches: int = 3):
    out = Path(output_dir)
    expected = json.loads((out / "urd_context.json").read_text(encoding="utf-8"))[
        "total_rules"
    ]
    all_items = []

    for i in range(1, num_batches + 1):
        f = out / f"response_batch_{i}.json"
        if not f.exists():
            print(f"ERROR: {f.name} not found")
            sys.exit(1)
        data = json.loads(f.read_text(encoding="utf-8"))
        if isinstance(data, dict) and "items" in data:
            data = data["items"]
        if not isinstance(data, list):
            print(f"ERROR: {f.name} unexpected format")
            sys.exit(1)
        all_items.extend(data)
        print(f"Batch {i}: {len(data)} items from {f.name}")

    seen, unique = set(), []
    for item in all_items:
        rid = item.get("rule_id", "")
        if rid in seen:
            print(f"WARNING: duplicate {rid}, keeping first")
            continue
        seen.add(rid)
        unique.append(item)

    out_file = out / "audit_response.json"
    out_file.write_text(
        json.dumps(unique, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"\nMerged: {len(unique)} items → {out_file.name}")
    if len(unique) != expected:
        print(f"WARNING: Expected {expected}, got {len(unique)}")


def main():
    if len(sys.argv) < 2:
        print("Usage: python merge.py <output_dir> [num_batches]")
        sys.exit(1)
    merge(sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 3)


if __name__ == "__main__":
    main()
