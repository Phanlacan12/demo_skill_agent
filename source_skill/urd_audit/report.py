"""Bước 3: audit_response.json + urd_context.json → 5 file báo cáo (+ checklist Excel đã
điền).

Usage:
    python report.py <output_dir> [--template references/checklist_template.xlsx]

Đọc: <output_dir>/audit_response.json, urd_context.json, manifest.json
Ghi: <output_dir>/report/<prefix>_result.json, _claims.json, _report.md, _gap_matrix.md,
_gap_list.md
     <output_dir>/report/<prefix>.xlsx  (nếu có --template)
"""

from __future__ import annotations

import argparse
import json
import shutil
from collections import Counter
from datetime import datetime
from pathlib import Path

RULES_FILE = Path(__file__).resolve().parent / "references" / "urd_checklist_rules.json"
VERDICTS = ["Đạt", "Không đạt", "N/A", "Cần người kiểm tra"]
DOC_NAMES = {
    "SRS": "SRS",
    "STRATEGY": "Tài liệu chiến lược",
    "PRD": "PRD",
    "URD_prev": "URD bản trước",
}
EXCEL_VERDICTS = {"Đạt", "Không đạt", "N/A"}  # danh sách thả xuống trong file mẫu


def _cell(s, n=None) -> str:
    s = str(s or "").replace("|", "/").replace("\n", " ").strip()
    return s if n is None or len(s) <= n else s[: n - 1] + "…"


def _safe(s: str) -> str:
    return "".join(c if c.isalnum() or c in "-_." else "_" for c in s).strip("_")


def conclude(results: list) -> str:
    """Quy tắc sheet Tổng hợp: chưa đánh giá → CHƯA HOÀN THÀNH; ≥1 Chính KĐ → KHÔNG ĐẠT;
    chỉ Phụ KĐ → ĐẠT CÓ ĐIỀU KIỆN."""
    if any(r["verdict"] not in EXCEL_VERDICTS for r in results):
        return "CHƯA HOÀN THÀNH"
    if any(r["verdict"] == "Không đạt" and r["level"] == "Chính" for r in results):
        return "KHÔNG ĐẠT"
    if any(r["verdict"] == "Không đạt" for r in results):
        return "ĐẠT CÓ ĐIỀU KIỆN"
    return "ĐẠT"


def generate(output_dir: Path, template: Path | None = None) -> dict:
    response = json.loads(
        (output_dir / "audit_response.json").read_text(encoding="utf-8")
    )
    ctx = json.loads((output_dir / "urd_context.json").read_text(encoding="utf-8"))
    mf_path = output_dir / "manifest.json"
    manifest = (
        json.loads(mf_path.read_text(encoding="utf-8")) if mf_path.exists() else {}
    )
    rules = json.loads(RULES_FILE.read_text(encoding="utf-8"))["rules"]
    resp_map = {i["rule_id"]: i for i in response}

    report_dir = output_dir / "report"
    report_dir.mkdir(parents=True, exist_ok=True)
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    product, version = manifest.get("product", ""), manifest.get("version", "")
    prefix = "_".join(p for p in ["Checklist_URD", _safe(product), _safe(version)] if p)
    urd_file = ctx.get("urd_file", "")
    ctx_map = {r["rule_id"]: r for r in ctx.get("rules", [])}
    srs_cov = (ctx.get("trace") or {}).get("srs_coverage")

    # ── Kết quả theo thứ tự rule trong checklist ──
    results = []
    for r in rules:
        i = resp_map.get(r["rule_id"], {})
        results.append(
            {
                "rule_id": r["rule_id"],
                "section": r["section"],
                "level": r["level"],
                "applies_to": r["applies_to"],
                "description": r["description"],
                "check_with": [
                    DOC_NAMES.get(d, d)
                    for d in dict.fromkeys(
                        r.get("external_docs", [])
                        + ctx_map.get(r["rule_id"], {}).get("missing_docs", [])
                    )
                ],
                "verdict": i.get("verdict", "Cần người kiểm tra"),
                "reason": i.get("reason", "Chưa được đánh giá"),
                "evidence": i.get("evidence", ""),
                "fix_request": i.get("fix_request", ""),
                "red_flags_found": i.get("red_flags_found", []),
                "confidence": i.get("confidence", 0),
            }
        )

    counts = Counter(r["verdict"] for r in results)
    summary = {k: counts.get(k, 0) for k in VERDICTS}
    kd_main = sum(
        1 for r in results if r["verdict"] == "Không đạt" and r["level"] == "Chính"
    )
    kd_minor = summary["Không đạt"] - kd_main
    judged = summary["Đạt"] + summary["Không đạt"]
    pass_rate = f"{summary['Đạt'] / judged * 100:.0f}%" if judged else "-"
    conclusion = conclude(results)
    # Kết luận chắc chắn dù các mục "Cần người kiểm tra" được xác nhận thế nào
    outlook = ""
    if conclusion == "CHƯA HOÀN THÀNH":
        if kd_main:
            outlook = (
                "Đã có tiêu chí Chính Không đạt: kết luận cuối sẽ là KHÔNG ĐẠT dù "
                "các mục cần kiểm tra được xác nhận thế nào."
            )
        elif kd_minor:
            outlook = (
                "Kết luận cuối tốt nhất là ĐẠT CÓ ĐIỀU KIỆN (đã có tiêu chí Phụ "
                "Không đạt)."
            )
    total = len(results)

    # ── GAP: Không đạt, Chính trước ──
    gaps: list[dict[str, object]] = []
    for r in sorted(
        (r for r in results if r["verdict"] == "Không đạt"),
        key=lambda r: r["level"] != "Chính",
    ):
        gaps.append(
            {
                "gap_id": f"GAP-{len(gaps) + 1:03d}",
                "rule_id": r["rule_id"],
                "level": r["level"],
                "description": r["reason"],
                "evidence": r["evidence"],
                "fix_request": r["fix_request"],
                "owner": "",
                "deadline": "",
                "status": "Mở",
            }
        )
    gap_by_rule = {g["rule_id"]: g for g in gaps}
    review = [r for r in results if r["verdict"] == "Cần người kiểm tra"]

    # ── Nhóm A–G ──
    groups = []
    for sec in dict.fromkeys(r["section"] for r in results):
        rs = [r for r in results if r["section"] == sec]
        c = Counter(r["verdict"] for r in rs)
        groups.append(
            {
                "name": sec,
                "rules": [r["rule_id"] for r in rs],
                "total": len(rs),
                **{k: c.get(k, 0) for k in VERDICTS},
                "kd_main": sum(
                    1
                    for r in rs
                    if r["verdict"] == "Không đạt" and r["level"] == "Chính"
                ),
                "group_verdict": conclude(rs),
            }
        )

    # 1. result.json
    f1 = report_dir / f"{prefix}_result.json"
    f1.write_text(
        json.dumps(
            {
                "urd_file": urd_file,
                "product": product,
                "version": version,
                "product_type": ctx.get("product_type", ""),
                "docs_available": ctx.get("docs_available", []),
                "date": now,
                "total": total,
                "summary": summary,
                "kd_main": kd_main,
                "kd_minor": kd_minor,
                "pass_rate": pass_rate,
                "conclusion": conclusion,
                "conclusion_outlook": outlook,
                "results": [
                    {**r, "gap": gap_by_rule.get(r["rule_id"])} for r in results
                ],
                "gaps": gaps,
                "groups": groups,
                "srs_coverage": srs_cov,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    # 2. claims.json
    f2 = report_dir / f"{prefix}_claims.json"
    f2.write_text(
        json.dumps(
            {
                "urd_file": urd_file,
                "extracted_at": now,
                "total": total,
                "trace": ctx.get("trace", {}),
                "rules": [
                    {
                        "rule_id": i["rule_id"],
                        "structured_claim": i.get("structured_claim"),
                    }
                    for i in response
                ],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    # 3. report.md
    docs_loaded = [d for d in ctx.get("docs_available", []) if d != "URD"]
    L = [
        "# Báo cáo Thẩm định URD",
        "",
        "| Mục | Giá trị |",
        "|---|---|",
        f"| Sản phẩm | {_cell(product) or '-'} |",
        f"| Phiên bản | {_cell(version) or '-'} |",
        f"| Loại SPDV | {ctx.get('product_type', '-')} |",
        f"| File URD | `{urd_file}` |",
        f"| Tài liệu đối chiếu đã nạp | {', '.join(docs_loaded) or 'Không có'} |",
        "| Ngoài phạm vi skill | Tài liệu chiến lược, PRD, URD bản trước: người "
        "thẩm định tự đối chiếu các tiêu chí liên quan |",
        f"| Ngày | {now} |",
        f"| **Kết luận gợi ý** | **{conclusion}** |",
        *([f"| Triển vọng | {outlook} |"] if outlook else []),
        "",
        "> Kết luận do agent đề xuất theo quy tắc của checklist; người thẩm định "
        "ghi ý kiến kết luận cuối cùng.",
        "",
        "## Tổng hợp",
        "",
        "| Số tiêu chí | Đạt | Không đạt | KĐ – Chính | KĐ – Phụ | N/A | Cần "
        "người kiểm tra | Tỷ lệ đạt |",
        "|---|---|---|---|---|---|---|---|",
        f"| {total} | {summary['Đạt']} | {summary['Không đạt']} | {kd_main} | "
        f"{kd_minor} | "
        f"{summary['N/A']} | {summary['Cần người kiểm tra']} | {pass_rate} |",
        "",
        "Tỷ lệ đạt = Đạt / (Đạt + Không đạt), không tính N/A.",
        "",
    ]
    if gaps:
        L += [
            "## Tiêu chí Không đạt",
            "",
            "| GAP | Mã | Mức | Vị trí | Yêu cầu chỉnh sửa |",
            "|---|---|---|---|---|",
        ]
        L += [
            (
                f"| {g['gap_id']} | {g['rule_id']} | {g['level']} | "
                f"{_cell(g['evidence'], 60)} | {_cell(g['fix_request'], 120)} |"
            )
            for g in gaps
        ]
        L.append("")
    if review:
        L += [
            "## Cần người kiểm tra",
            "",
            "| Mã | Mức | Đối chiếu với | Nội dung cần xác nhận |",
            "|---|---|---|---|",
        ]
        L += [
            (
                f"| {r['rule_id']} | {r['level']} | "
                f"{', '.join(r['check_with']) or '-'} | {_cell(r['reason'], 140)} "
                "|"
            )
            for r in review
        ]
        L.append("")
    L += _srs_section(srs_cov)
    L += ["## Chi tiết theo nhóm", ""]
    for g in groups:
        L += [
            f"### {g['name']} — {g['group_verdict']}",
            "",
            "| Mã | Mức | Kết quả | Vị trí / bằng chứng | Lý do |",
            "|---|---|---|---|---|",
        ]
        L += [
            (
                f"| {r['rule_id']} | {r['level']} | {r['verdict']} | "
                f"{_cell(r['evidence'], 50)} | {_cell(r['reason'], 100)} |"
            )
            for r in results
            if r["section"] == g["name"]
        ]
        L.append("")
    f3 = report_dir / f"{prefix}_report.md"
    f3.write_text("\n".join(L), encoding="utf-8")

    # 4. gap_matrix.md
    M = [
        f"# Ma trận kết quả theo {len(groups)} nhóm tiêu chí URD",
        "",
        "| # | Nhóm | Tổng | Đạt | Không đạt | KĐ – Chính | N/A | Cần người kiểm "
        "tra | Kết luận nhóm |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    M += [
        f"| {n} | {g['name']} | {g['total']} | {g['Đạt']} | {g['Không đạt']} | "
        f"{g['kd_main']} | "
        f"{g['N/A']} | {g['Cần người kiểm tra']} | {g['group_verdict']} |"
        for n, g in enumerate(groups, 1)
    ]
    f4 = report_dir / f"{prefix}_gap_matrix.md"
    f4.write_text("\n".join(M), encoding="utf-8")

    # 5. gap_list.md
    G = [
        "# Danh sách tồn tại (GAP) — Chính trước, Phụ sau",
        "",
        "| GAP ID | Mã | Mức | Mô tả | Yêu cầu chỉnh sửa | Owner | Deadline | Status |",
        "|---|---|---|---|---|---|---|---|",
    ]
    G += [
        f"| {g['gap_id']} | {g['rule_id']} | {g['level']} | "
        f"{_cell(g['description'], 80)} | "
        f"{_cell(g['fix_request'], 80)} | | | Mở |"
        for g in gaps
    ]
    f5 = report_dir / f"{prefix}_gap_list.md"
    f5.write_text("\n".join(G), encoding="utf-8")

    files = [f1.name, f2.name, f3.name, f4.name, f5.name]

    # 6. Checklist Excel đã điền (tùy chọn)
    if template:
        files.append(
            fill_excel(
                template, report_dir / f"{prefix}.xlsx", results, ctx, manifest, now
            ).name
        )

    return {
        "summary": summary,
        "conclusion": conclusion,
        "outlook": outlook,
        "gap_count": len(gaps),
        "review_count": len(review),
        "pass_rate": pass_rate,
        "files": files,
    }


def _srs_section(cov) -> list:
    """Truy vết URD → SRS: tham khảo cho bước thẩm định SRS (SRS-D03), không tính vào
    kết quả 59 tiêu chí URD."""
    L = ["## Truy vết URD → SRS (tham khảo)", ""]
    if not isinstance(cov, dict):
        return L + ["Chưa nạp SRS nên chưa lập truy vết.", ""]
    miss, extra = cov.get("urd_not_in_srs") or [], cov.get("srs_not_in_urd") or []
    L += [
        f"Cách ánh xạ: {cov.get('how') or '-'}. Mã URD được SRS dẫn chiếu: "
        f"{len(cov.get('srs_ref_ids') or [])}. "
        f"Yêu cầu URD chưa có trong SRS: {len(miss)}. Dẫn chiếu trong SRS không "
        f"có trong URD: {len(extra)}.",
        "",
    ]
    if miss:
        L += ["- Yêu cầu URD chưa có trong SRS: " + ", ".join(map(str, miss))]
    if extra:
        L += ["- Dẫn chiếu trong SRS không có trong URD: " + ", ".join(map(str, extra))]
    if cov.get("note"):
        L += [f"- Ghi chú: {_cell(cov['note'])}"]
    return L + [
        "",
        "> Không tính vào kết quả URD; dùng khi thẩm định SRS (tiêu chí SRS-D03).",
        "",
    ]


def fill_excel(
    template: Path, dest: Path, results: list, ctx: dict, manifest: dict, now: str
) -> Path:
    """Điền sheet URD (cột G/H/I) và phần thông tin sheet Tổng hợp (sản phẩm, URD, SRS).
    Sheet SRS, PRD không điền. Giữ nguyên công thức."""
    import openpyxl

    shutil.copyfile(template, dest)
    wb = openpyxl.load_workbook(dest)
    ws = wb["URD"]
    by_id = {r["rule_id"]: r for r in results}
    for row in range(5, ws.max_row + 1):
        r = by_id.get(str(ws.cell(row, 2).value or "").strip())
        if not r:
            continue
        v = r["verdict"]
        ws.cell(row, 7).value = (
            v if v in EXCEL_VERDICTS else None
        )  # để trống → Tổng hợp tính là chưa đánh giá
        ws.cell(row, 8).value = r["evidence"] or None
        if v == "Không đạt":
            note = r["fix_request"]
        elif v == "Cần người kiểm tra":
            note = f"Cần người kiểm tra: {r['reason']}"
        else:
            note = r["reason"]
        ws.cell(row, 9).value = note or None

    if "Tổng hợp" in wb.sheetnames:
        th = wb["Tổng hợp"]
        srs_file = (manifest.get("docs") or {}).get("SRS", {}).get("file", "")
        info = {
            3: manifest.get("product"),
            5: ctx.get("product_type"),
            6: manifest.get("version"),
            8: Path(ctx.get("urd_file", "")).name,
            9: Path(srs_file).name if srs_file else None,
            12: "Agent tự động (cần người thẩm định xác nhận)",
            13: now.split(" ")[0],
        }
        for row, val in info.items():
            if val:
                th.cell(row, 2).value = val
    wb.save(dest)
    return dest


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("output_dir")
    ap.add_argument("--template", help="File checklist Excel mẫu để điền kết quả")
    args = ap.parse_args()
    res = generate(
        Path(args.output_dir), Path(args.template) if args.template else None
    )
    s = res["summary"]
    print(
        f"Kết luận gợi ý: {res['conclusion']} — Đạt {s['Đạt']}, Không đạt "
        f"{s['Không đạt']}, "
        f"N/A {s['N/A']}, Cần người kiểm tra {s['Cần người kiểm tra']}, tỷ lệ đạt "
        f"{res['pass_rate']}"
    )
    if res["outlook"]:
        print(res["outlook"])
    print(f"Files: {', '.join(res['files'])}")


if __name__ == "__main__":
    main()
