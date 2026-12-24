"""Xem và đo bước định tuyến trên một tài liệu thật, KHÔNG gọi LLM (không tốn tiền).

    # xem mỗi tiêu chí được đưa những section nào
    python -m src.retrieval.cli --doc path/lld.docx --kind lld

    # đo recall: tỷ lệ section chứa bằng chứng đúng (người gán nhãn) nằm trong tập
    # được chọn
    python -m src.retrieval.cli --doc path/lld.docx --kind lld --labels labels.yaml

labels.yaml: mã tiêu chí -> danh sách đoạn tên section chứa bằng chứng (khớp không dấu,
một phần đường dẫn):
    LLD-RES-01: ["Cơ chế thử lại"]
    LLD-DB-02: ["Thiết kế CSDL > Chỉ mục", "Bảng giao dịch"]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import yaml
from src.checklist.evidence import canon
from src.checklist.models import Criterion, get_checklist
from src.config import get_settings
from src.parsers.doc_parser import parse_document
from src.retrieval.router import Route, SectionIndex


def criteria_for(kind: str, ids: list[str] | None = None) -> list[Criterion]:
    """Tiêu chí LLM của tài liệu `kind` và tiêu chí đối chiếu có dùng tài liệu đó."""
    out = [
        c
        for c in get_checklist().criteria
        if c.method == "llm"
        and (c.document == kind or (c.document == "cross" and kind in c.compare))
    ]
    return [c for c in out if c.id in ids] if ids else out


def recall(
    index: SectionIndex, routes: dict[str, Route], labels: dict[str, list[str]]
) -> dict:
    """Mỗi nhãn là một đoạn tên section; nhãn "trúng" nếu một section được chọn có đường
    dẫn chứa nó."""
    per: dict[str, dict] = {}
    for cid, wanted in labels.items():
        if cid not in routes:
            continue
        chosen = [canon(index.units[i].path) for i in routes[cid].units]
        hit = [w for w in wanted if any(canon(w) in p for p in chosen)]
        per[cid] = {
            "recall": len(hit) / len(wanted) if wanted else 1.0,
            "missed": [w for w in wanted if w not in hit],
        }
    values = [v["recall"] for v in per.values()]
    return {
        "mean_recall": sum(values) / len(values) if values else None,
        "criteria": per,
    }


def main(argv=None) -> int:
    p = argparse.ArgumentParser(
        description="Xem/đo định tuyến section cho từng tiêu chí (không gọi LLM)"
    )
    p.add_argument("--doc", type=Path, required=True)
    p.add_argument("--kind", choices=["sad", "lld"], required=True)
    p.add_argument(
        "--labels",
        type=Path,
        help="YAML/JSON: mã tiêu chí -> các đoạn tên section chứa bằng chứng",
    )
    p.add_argument("--criteria", help="Chỉ các mã này, phân cách bằng dấu phẩy")
    p.add_argument("--json", action="store_true", help="In kết quả dạng JSON")
    args = p.parse_args(argv)

    s = get_settings()
    tree = parse_document(args.doc)
    index = SectionIndex(tree)
    crit = criteria_for(args.kind, args.criteria.split(",") if args.criteria else None)
    routes = {
        c.id: index.route(c, s.route_top_k, s.route_criterion_chars) for c in crit
    }
    labels = (
        yaml.safe_load(args.labels.read_text(encoding="utf-8")) if args.labels else {}
    )
    routed = tree.render(s.max_doc_chars)[1] != []
    route_items = {
        cid: [
            {"path": index.units[i].path, "score": round(r.scores.get(i, 0.0), 2)}
            for i in r.units
        ]
        for cid, r in routes.items()
    }
    rc = recall(index, routes, labels) if labels else None
    result = {
        "document": str(args.doc),
        "sections": index.n,
        "routed": routed,
        "routes": route_items,
        "recall": rc,
    }
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    print(
        f"{args.doc}: {index.n} section; "
        + (
            "vượt giới hạn -> sẽ định tuyến"
            if routed
            else "vừa giới hạn -> gửi nguyên văn"
        )
    )
    for cid, items in route_items.items():
        print(f"\n{cid}  ({routes[cid].chars:,} ký tự)")
        for it in items:
            print(f"  {it['score']:>6}  {it['path']}")
    if rc:
        print(
            f"\nRecall trung bình: {rc['mean_recall']:.0%}"
            if rc["mean_recall"] is not None
            else "\nKhông có nhãn khớp"
        )
        for cid, v in rc["criteria"].items():
            if v["missed"]:
                print(f"  {cid}: {v['recall']:.0%}, thiếu {v['missed']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
