"""Đổi goldset của skill (eval/labels.json) sang dạng skillops đọc được.

    python chuan_bi_du_lieu.py --labels <skill>/eval/labels.json --out data
    python chuan_bi_du_lieu.py --labels ... --srs-code ket_qua/srs_code.json --out data

Ghi ra:
- data/goldset.jsonl: mỗi dòng một yêu cầu SRS có nhãn chuyên gia
    input          JSON của yêu cầu (srs_id, title, quote, section) -> runner đọc
    label          nhãn chuyên gia (5 nhãn; Code dư đổi theo --code-du-as như eval.py)
    gold_evidence  dẫn chứng của chuyên gia (scorer file_recall dùng)
    + srs_id, stratum, should_defer, annotation_method, confidence
- data/replay.json: nhận định thô đã có của skill, theo srs_id, để chế độ offline
  phát lại. Lấy từ --srs-code nếu có, không thì từ skill_status/skill_note lưu kèm
  trong labels.json.

--only-replayable: chỉ giữ yêu cầu có nhận định để phát lại (goldset cho demo offline).

goldset chứa trích đoạn SRS và code của dự án: KHÔNG commit thư mục data/ lên git.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

LABELS_5 = {"Khớp", "Khớp một phần", "Sai lệch", "Chưa làm", "Cần người kiểm tra"}


def build(labels_path: Path, srs_code: Path | None, code_du_as: str, only: bool):
    """-> (dòng goldset, {srs_id: nhận định thô})."""
    labels = json.loads(labels_path.read_text(encoding="utf-8"))["labels"]
    replay: dict[str, dict] = {}
    if srs_code:
        data = json.loads(srs_code.read_text(encoding="utf-8"))
        replay = {r["srs_id"]: r for r in data.get("rows", data) if r.get("srs_id")}
    else:
        for g in labels:
            if g.get("srs_id") and g.get("skill_status"):
                replay[g["srs_id"]] = {
                    "srs_id": g["srs_id"],
                    "status": g["skill_status"],
                    "note": g.get("skill_note") or "",
                    "evidence": [],
                }
    rows = []
    for g in labels:
        gold = g.get("ground_truth")
        if gold == "Code dư":
            gold = code_du_as
        if not g.get("srs_id") or gold not in LABELS_5:
            continue  # ca ngược (Code dư không có srs_id), Ngoài phạm vi, chưa gán nhãn
        if only and g["srs_id"] not in replay:
            continue
        req = {
            "srs_id": g["srs_id"],
            "title": g.get("srs_title", ""),
            "quote": g.get("srs_quote", ""),
            "section": g.get("srs_section", ""),
        }
        rows.append(
            {
                "input": json.dumps(req, ensure_ascii=False),
                "label": gold,
                "srs_id": g["srs_id"],
                "stratum": g.get("stratum") or "",
                "should_defer": bool(g.get("should_defer")),
                "annotation_method": g.get("annotation_method") or "",
                "confidence": g.get("confidence") or "",
                "gold_evidence": [
                    {k: e.get(k) for k in ("file", "line_start", "line_end")}
                    for e in g.get("evidence") or []
                ],
            }
        )
    return rows, replay


def main() -> None:
    """Đọc tham số, ghi goldset.jsonl và replay.json, in phân bố nhãn."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--labels", required=True, type=Path)
    ap.add_argument("--srs-code", type=Path, help="srs_code.json để phát lại")
    ap.add_argument("--out", default=Path("data"), type=Path)
    ap.add_argument("--code-du-as", default="Khớp")
    ap.add_argument("--only-replayable", action="store_true")
    a = ap.parse_args()
    rows, replay = build(a.labels, a.srs_code, a.code_du_as, a.only_replayable)
    a.out.mkdir(parents=True, exist_ok=True)
    with (a.out / "goldset.jsonl").open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    (a.out / "replay.json").write_text(
        json.dumps(replay, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    print(f"goldset: {len(rows)} dòng -> {a.out / 'goldset.jsonl'}")
    print(f"replay:  {len(replay)} nhận định -> {a.out / 'replay.json'}")
    print("nhãn:", dict(Counter(r["label"] for r in rows)))


if __name__ == "__main__":
    main()
