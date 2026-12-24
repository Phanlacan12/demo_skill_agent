"""Bước 0: Trích raw content của URD (+ SRS để đối chiếu) — chỉ đọc, KHÔNG phán xét.

Usage:
    python extract.py <output_dir> --urd URD.docx --srs SRS.docx --type "Mới|Nâng cấp"
                      [--product "Tên SPDV"] [--version "x.y.z"]

Output trong <output_dir>:
    raw_urd.json, raw_srs.json (nếu nạp SRS)
    manifest.json — loại SPDV, phiên bản, danh sách tài liệu đã nạp
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from docx import Document
from docx.opc.exceptions import PackageNotFoundError
from docx.oxml.ns import qn

DOC_KEYS = {"urd": "URD", "srs": "SRS"}
PRODUCT_TYPES = ("Mới", "Nâng cấp")


def _has_drawing(para) -> bool:
    """Ảnh DrawingML (w:drawing) và ảnh/đối tượng nhúng kiểu cũ VML/OLE (w:pict,
    w:object, v:imagedata)."""
    xml = para._element.xml
    return any(
        tag in xml
        for tag in (
            "w:drawing",
            "wp:inline",
            "wp:anchor",
            "w:pict",
            "w:object",
            "v:imagedata",
        )
    )


def _first_heading1(paragraphs: list) -> int | None:
    """Index paragraph Heading 1 đầu tiên — mọi thứ trước nó là front matter (bìa, bảng
    ký, lịch sử, mục lục)."""
    for p in paragraphs:
        if p["text"] and p["style"] == "Heading 1":
            return p["index"]
    return None


def _numbering_part(doc):
    """Phần numbering.xml; None nếu tài liệu không có danh sách đánh số."""
    for rel in doc.part.rels.values():
        if rel.reltype.endswith("/numbering"):
            return rel.target_part.element
    return None


def _val(parent, tag: str, default=None):
    """Thuộc tính w:val của thẻ con trực tiếp `tag`."""
    child = parent.find(qn(tag)) if parent is not None else None
    return child.get(qn("w:val")) if child is not None else default


def _auto_numbers(doc) -> dict:
    """Nhãn đánh số tự động của Word theo paragraph XML, vd {<w:p>: "UR01"}.

    Nhãn không nằm trong text nên python-docx trả ô rỗng. URD thường để cột "Mã yêu cầu"
    đánh số tự động: bỏ qua thì mọi yêu cầu bị coi là không có mã.
    """
    root = _numbering_part(doc)
    if root is None:
        return {}
    abstracts = {
        a.get(qn("w:abstractNumId")): a for a in root.findall(qn("w:abstractNum"))
    }
    nums = {n.get(qn("w:numId")): n for n in root.findall(qn("w:num"))}
    levels, starts = {}, {}
    for num_id, num in nums.items():
        abstract = abstracts.get(_val(num, "w:abstractNumId"))
        if abstract is None:
            continue
        for lvl in abstract.findall(qn("w:lvl")):
            key = (num_id, int(lvl.get(qn("w:ilvl"))))
            levels[key] = (
                _val(lvl, "w:numFmt", "decimal"),
                _val(lvl, "w:lvlText", "") or "",
            )
            starts[key] = int(_val(lvl, "w:start", "1"))
        for over in num.findall(qn("w:lvlOverride")):
            start = _val(over, "w:startOverride")
            if start is not None:
                starts[(num_id, int(over.get(qn("w:ilvl"))))] = int(start)

    labels, seen = {}, set()
    counters: dict[str, dict[int, int]] = {}
    for p in doc.element.body.iter(qn("w:p")):
        ppr = p.find(qn("w:pPr"))
        num_pr = ppr.find(qn("w:numPr")) if ppr is not None else None
        num_id, level = _val(num_pr, "w:numId"), int(_val(num_pr, "w:ilvl", "0"))
        if (num_id, level) not in levels:
            continue
        # các w:num cùng abstractNum đếm chung, trừ khi có startOverride (bắt đầu lại)
        group = counters.setdefault(_val(nums[num_id], "w:abstractNumId"), {})
        restart = (
            num_id not in seen and nums[num_id].find(qn("w:lvlOverride")) is not None
        )
        seen.add(num_id)
        if level not in group or restart:
            group[level] = starts[(num_id, level)]
        else:
            group[level] += 1
        for deeper in [k for k in group if k > level]:
            del group[deeper]
        fmt, text = levels[(num_id, level)]
        if fmt in ("bullet", "none"):
            continue
        for n in range(level + 1):
            value = group.get(n, starts.get((num_id, n), 1))
            zero = levels.get((num_id, n), ("", ""))[0] == "decimalZero"
            text = text.replace(f"%{n + 1}", f"{value:02d}" if zero else str(value))
        labels[p] = text.strip()
    return labels


def _cell_text(cell, labels: dict) -> str:
    """Text của ô; ô rỗng mà có đánh số tự động -> nhãn số."""
    text = cell.text.strip()
    if text:
        return text
    return next((labels[p._p] for p in cell.paragraphs if p._p in labels), "")


def extract_docx(path: Path) -> dict:
    doc = Document(str(path))
    labels = _auto_numbers(doc)

    paragraphs = []
    for i, para in enumerate(doc.paragraphs, 1):
        runs = para.runs
        paragraphs.append(
            {
                "index": i,
                "text": para.text.strip(),
                "style": para.style.name if para.style else "",
                "all_bold": bool(runs and all(r.bold for r in runs if r.text.strip())),
                "all_italic": bool(
                    runs and all(r.italic for r in runs if r.text.strip())
                ),
                "has_image": _has_drawing(para),
            }
        )

    # after_paragraph = N: bảng nằm ngay sau paragraph thứ N (1-based)
    table_positions, p_counter = [], 0
    for child in doc.element.body.iterchildren():
        tag = child.tag.split("}")[-1]
        if tag == "p":
            p_counter += 1
        elif tag == "tbl":
            table_positions.append(p_counter)

    tables = []
    for i, table in enumerate(doc.tables, 1):
        data = [[_cell_text(cell, labels) for cell in row.cells] for row in table.rows]
        tables.append(
            {
                "table_index": i,
                "rows": len(table.rows),
                "cols": len(table.columns) if table.rows else 0,
                "after_paragraph": (
                    table_positions[i - 1] if i - 1 < len(table_positions) else None
                ),
                "data": data,
            }
        )

    # Header/footer: thường chứa mã số, phiên bản tài liệu
    header_footer = []
    for s_idx, section in enumerate(doc.sections, 1):
        for kind, part in (("header", section.header), ("footer", section.footer)):
            text = " | ".join(p.text.strip() for p in part.paragraphs if p.text.strip())
            if text:
                header_footer.append({"section": s_idx, "kind": kind, "text": text})

    return {
        "file": str(path),
        "file_name": path.name,
        "total_paragraphs": len(paragraphs),
        "total_tables": len(tables),
        "total_images": sum(1 for p in paragraphs if p["has_image"]),
        "first_heading1_index": _first_heading1(paragraphs),
        "header_footer": header_footer,
        "paragraphs": paragraphs,
        "tables": tables,
    }


def main():
    ap = argparse.ArgumentParser(description="Trích raw content URD (+ SRS)")
    ap.add_argument("output_dir")
    ap.add_argument("--urd", required=True, help="URD cần thẩm định (.docx)")
    ap.add_argument("--srs", help="SRS cùng bộ để đối chiếu (.docx), khuyến nghị")
    ap.add_argument("--type", required=True, choices=PRODUCT_TYPES, help="Loại SPDV")
    ap.add_argument("--product", default="")
    ap.add_argument("--version", default="")
    args = ap.parse_args()

    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    loaded = {}
    for key, label in DOC_KEYS.items():
        src = getattr(args, key)
        if not src:
            continue
        path = Path(src)
        if not path.exists():
            print(f"ERROR: {label} not found: {path}")
            sys.exit(2)
        if path.suffix.lower() != ".docx":
            print(f"ERROR: {label} phải là .docx: {path}")
            sys.exit(3)
        try:
            raw = extract_docx(path)
        except (PackageNotFoundError, ValueError, IOError) as e:
            print(f"ERROR: Cannot read {label}: {e}")
            sys.exit(3)
        out_file = out_dir / f"raw_{key}.json"
        out_file.write_text(
            json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        loaded[label] = {"file": str(path), "raw": out_file.name}
        print(
            f"{label}: {raw['total_paragraphs']} paragraphs, "
            f"{raw['total_tables']} tables, "
            f"{raw['total_images']} images → {out_file.name}"
        )

    if "SRS" not in loaded:
        print(
            "WARNING: thiếu SRS → các rule đối chiếu SRS (A03, A04, A06, A08, "
            "A16, C04, F03, F06) không được 'Đạt'"
        )
    print(
        "NOTE: nhóm G (chiến lược)"
        + (", E11, E13, E14 (URD bản trước, PRD)" if args.type == "Nâng cấp" else "")
        + (
            " cần tài liệu ngoài phạm vi skill → agent chấm phần có trong URD, "
            "còn lại 'Cần người kiểm tra'"
        )
    )

    manifest = {
        "product": args.product,
        "version": args.version,
        "product_type": args.type,
        "docs": loaded,
        "docs_available": sorted(loaded),
    }
    (out_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"Saved manifest.json — docs: {', '.join(sorted(loaded))}")


if __name__ == "__main__":
    main()
