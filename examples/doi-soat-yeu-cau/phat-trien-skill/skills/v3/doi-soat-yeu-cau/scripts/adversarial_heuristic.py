#!/usr/bin/env python3
"""adversarial_heuristic.py — Heuristic adversarial reclassification.

Phân tích trường note của skill output để tìm mâu thuẫn ẩn:
KMP/Khớp có note mô tả lỗi logic → nâng lên Mâu thuẫn (Sai lệch).

Sử dụng:
  python adversarial_heuristic.py --input srs_code.json --output adversarial_srs_code.json
  python adversarial_heuristic.py --input srs_code.json --output out.json --threshold-kmp 3 --threshold-khop 5
"""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from pathlib import Path

STRONG_PATTERNS = [
    r"chưa đúng",
    r"không phải",
    r"khác với.*(?:yêu cầu|SRS|mô tả)",
    r"chứ không phải",
    r"khác (?:SRS|yêu cầu|thông điệp|chữ|mẫu)",
    r"thay bằng",
    r"bị ghi đè",
    r"bị comment",
    r"không gọi.*màn hình",
    r"không phải.*màn hình",
    r"gần nghĩa chứ không",
    r"câu thông báo khác",
]

MEDIUM_PATTERNS = [
    r"nhưng.*(?:khóa|chỉ xem|không cho)",
    r"nhưng.*không có",
    r"không (?:lọc|tìm|nhập) theo",
    r"không có (?:nút|ô|thông báo|menu|chức năng).*(?:như|theo) (?:SRS|yêu cầu)",
    r"chưa có thông báo.*(?:yêu cầu|SRS)",
    r"không mở.*như yêu cầu",
    r"'[^']+' chứ",
    r"báo '[^']+',.*(?:chưa đúng|khác|không phải)",
    r"(?:thành công|lỗi) báo '[^']+'.+(?:khác|chưa đúng|không phải)",
]

WEAK_PATTERNS = [
    r"(?:câu|chữ|thông điệp) (?:thông báo )?(?:khác|hơi khác)",
    r"không có.*(?:thông báo|nút|menu|ô).*(?:riêng|như)",
    r"chưa (?:khẳng định|xác nhận)",
    r"gần nhất.*không phải",
]


def score_contradictions(note: str) -> tuple[int, list[tuple[str, str]]]:
    if not note:
        return 0, []
    matches = []
    score = 0
    for pat in STRONG_PATTERNS:
        if re.search(pat, note, re.IGNORECASE):
            score += 3
            matches.append(("STRONG", pat))
    for pat in MEDIUM_PATTERNS:
        if re.search(pat, note, re.IGNORECASE):
            score += 2
            matches.append(("MEDIUM", pat))
    for pat in WEAK_PATTERNS:
        if re.search(pat, note, re.IGNORECASE):
            score += 1
            matches.append(("WEAK", pat))
    return score, matches


def run_adversarial(
    rows: list[dict],
    threshold_kmp: int = 3,
    threshold_khop: int = 5,
) -> tuple[list[dict], list[dict]]:
    upgraded_details = []
    for row in rows:
        old_status = row["status"]
        note = row.get("note", "")

        if old_status == "Khớp một phần":
            threshold = threshold_kmp
        elif old_status == "Khớp":
            threshold = threshold_khop
        else:
            continue

        score, matches = score_contradictions(note)
        if score >= threshold:
            row["status"] = "Mâu thuẫn"
            row["contradictions"] = [
                {"pattern": m[1], "strength": m[0]} for m in matches
            ]
            upgraded_details.append(
                {
                    "srs_id": row["srs_id"],
                    "old_status": old_status,
                    "score": score,
                    "patterns": [m[1] for m in matches[:3]],
                }
            )

    return rows, upgraded_details


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Heuristic adversarial reclassification"
    )
    parser.add_argument("--input", required=True, help="Input srs_code.json")
    parser.add_argument(
        "--output", required=True, help="Output adversarial srs_code.json"
    )
    parser.add_argument(
        "--threshold-kmp", type=int, default=3, help="Score threshold KMP → Sai lệch"
    )
    parser.add_argument(
        "--threshold-khop", type=int, default=5, help="Score threshold Khớp → Sai lệch"
    )

    args = parser.parse_args()
    data = json.loads(Path(args.input).read_text(encoding="utf-8"))
    rows = data["rows"]

    rows, details = run_adversarial(rows, args.threshold_kmp, args.threshold_khop)

    output = {"rows": rows, "unmapped": data.get("unmapped", [])}
    Path(args.output).write_text(
        json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    print(f"Upgraded {len(details)} cases to Mâu thuẫn")
    dist = Counter(r["status"] for r in rows)
    print("\nStatus distribution:")
    for s, c in dist.most_common():
        print(f"  {s}: {c}")
    print("\nUpgraded cases:")
    for d in sorted(details, key=lambda x: x["srs_id"]):
        print(f"  {d['srs_id']}: {d['old_status']} → Mâu thuẫn (score={d['score']})")


if __name__ == "__main__":
    main()
