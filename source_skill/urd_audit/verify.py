"""Verify gates cho URD Audit — chạy sau mỗi bước.

Usage:
    python verify.py gate1 <output_dir>
    python verify.py gate2 <output_dir>
    python verify.py gate3 <output_dir>/report
"""

import json
import os
import sys
from pathlib import Path

RULES_FILE = Path(__file__).resolve().parent / "references" / "urd_checklist_rules.json"
VERDICTS = {"Đạt", "Không đạt", "N/A", "Cần người kiểm tra"}
PRODUCT_TYPES = {"Mới", "Nâng cấp"}
CTX_FIELDS = {
    "rule_id",
    "section",
    "description",
    "level",
    "applies_to",
    "scope",
    "check_type",
    "cross_docs",
    "external_docs",
    "red_flags",
    "heading_found",
    "heading_path",
    "has_image",
    "section_text",
    "cross_evidence",
    "missing_docs",
}
RESP_FIELDS = {
    "rule_id",
    "verdict",
    "reason",
    "evidence",
    "fix_request",
    "red_flags_found",
    "structured_claim",
    "confidence",
}
MAP_RATIO = 0.70


def _load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _rules():
    data = _load(RULES_FILE)
    return data["rules"]


def gate1(output_dir: str) -> bool:
    """Gate 1: urd_context.json sau bước 1 (phân tích cấu trúc + gom bằng chứng đối
    chiếu)."""
    try:
        ctx = _load(Path(output_dir) / "urd_context.json")
    except Exception as e:
        print(f"  V1.1: FAIL — cannot read urd_context.json: {e}")
        print("GATE 1: FAIL")
        return False

    rules = _rules()
    expected_ids = {r["rule_id"] for r in rules}
    ext = {r["rule_id"]: r.get("external_docs", []) for r in rules}
    ctx_rules = ctx.get("rules", [])
    ids = {r.get("rule_id") for r in ctx_rules}
    docs = set(ctx.get("docs_available", []))
    section_rules = [r for r in ctx_rules if r.get("scope") == "section"]
    mapped = [r for r in section_rules if r.get("heading_found")]
    need_mapped = int(len(section_rules) * MAP_RATIO + 0.999)

    def cross_ok(r):
        for d in r.get("cross_docs", []):
            if d in docs:
                if not (r.get("cross_evidence") or {}).get(d, "").strip():
                    return False
            elif d not in r.get("missing_docs", []):
                return False
        return True

    checks = [
        ("V1.1", "valid JSON", True),
        (
            "V1.2",
            f"total_rules={ctx.get('total_rules')}=={len(rules)} và "
            f"rules[]={len(ctx_rules)}",
            ctx.get("total_rules") == len(rules) == len(ctx_rules),
        ),
        ("V1.3", "rule_id khớp rules file", ids == expected_ids),
        (
            "V1.4",
            f"product_type={ctx.get('product_type')!r} hợp lệ",
            ctx.get("product_type") in PRODUCT_TYPES,
        ),
        ("V1.5", "URD có trong docs_available", "URD" in docs),
        (
            "V1.6",
            f"headings={ctx.get('stats', {}).get('headings', 0)}>=5",
            ctx.get("stats", {}).get("headings", 0) >= 5,
        ),
        (
            "V1.7",
            "rule scope=section map heading "
            f"{len(mapped)}/{len(section_rules)}>={need_mapped}",
            len(mapped) >= need_mapped,
        ),
        (
            "V1.8",
            f"đủ {len(CTX_FIELDS)} trường mỗi rule",
            all(CTX_FIELDS <= set(r) for r in ctx_rules),
        ),
        (
            "V1.9",
            "section_text có khi heading_found hoặc scope front_matter/document",
            all(
                r.get("section_text", "").strip()
                or (r.get("scope") == "section" and not r.get("heading_found"))
                for r in ctx_rules
            ),
        ),
        (
            "V1.10",
            "cross_evidence đủ cho tài liệu có nạp, missing_docs cho tài liệu "
            "không nạp",
            all(cross_ok(r) for r in ctx_rules),
        ),
        (
            "V1.11",
            "trace có urd_req_ids, goal_ids, process_step_ids (và srs_coverage "
            "nếu nạp SRS)",
            all(
                isinstance(ctx.get("trace", {}).get(k), list)
                for k in ("urd_req_ids", "goal_ids", "process_step_ids")
            )
            and (
                "SRS" not in docs
                or isinstance(ctx.get("trace", {}).get("srs_coverage"), dict)
            ),
        ),
        (
            "V1.12",
            "đã chạy spellcheck.py (có spellcheck.json) và section_text URD-A14 "
            "có '[Công cụ chính tả]'",
            (Path(output_dir) / "spellcheck.json").exists()
            and "[Công cụ chính tả]"
            in next(
                (
                    r.get("section_text", "")
                    for r in ctx_rules
                    if r.get("rule_id") == "URD-A14"
                ),
                "",
            ),
        ),
        (
            "V1.13",
            "external_docs khớp rules file (tài liệu ngoài phạm vi không bị bỏ sót)",
            all(
                r.get("external_docs", []) == ext.get(r.get("rule_id"), [])
                for r in ctx_rules
            ),
        ),
    ]
    bad = [r.get("rule_id") for r in ctx_rules if not cross_ok(r)]
    if bad:
        print(f"  (V1.10 lỗi ở: {', '.join(bad)})")
    return _print_checks(checks, "GATE 1")


def gate2(output_dir: str) -> bool:
    """Gate 2: audit_response.json sau bước 2."""
    out = Path(output_dir)
    try:
        resp = _load(out / "audit_response.json")
        ctx = _load(out / "urd_context.json")
    except Exception as e:
        print(f"  V2.1: FAIL — cannot read: {e}")
        print("GATE 2: FAIL")
        return False
    if not isinstance(resp, list):
        print("  V2.1: FAIL — audit_response.json phải là JSON array")
        print("GATE 2: FAIL")
        return False

    rmap = {r["rule_id"]: r for r in ctx["rules"]}
    is_new = ctx.get("product_type") == "Mới"

    def s(v):
        return str(v or "").strip()

    def fails(cond):
        return [i.get("rule_id") for i in resp if not cond(i)]

    rules_checks = [
        ("V2.3", f"đủ {len(RESP_FIELDS)} trường", lambda i: RESP_FIELDS <= set(i)),
        (
            "V2.4",
            "verdict thuộc Đạt / Không đạt / N/A / Cần người kiểm tra",
            lambda i: i.get("verdict") in VERDICTS,
        ),
        (
            "V2.6",
            "confidence trong [0,1]",
            lambda i: isinstance(i.get("confidence"), (int, float))
            and 0 <= i["confidence"] <= 1,
        ),
        ("V2.7", "mọi verdict có reason", lambda i: s(i.get("reason"))),
        (
            "V2.8",
            "Đạt / Không đạt có evidence (vị trí: mục, trang, bảng, mã)",
            lambda i: i.get("verdict") not in ("Đạt", "Không đạt")
            or s(i.get("evidence")),
        ),
        (
            "V2.9",
            "Không đạt có fix_request",
            lambda i: i.get("verdict") != "Không đạt" or s(i.get("fix_request")),
        ),
        (
            "V2.10",
            "rule áp dụng 'Nâng cấp' với SPDV Mới → N/A",
            lambda i: not (
                is_new
                and rmap.get(i.get("rule_id"), {}).get("applies_to") == "Nâng cấp"
            )
            or i.get("verdict") == "N/A",
        ),
        (
            "V2.11",
            "thiếu SRS (missing_docs) hoặc cần tài liệu ngoài phạm vi "
            "(external_docs) → không được Đạt",
            lambda i: not (
                rmap.get(i.get("rule_id"), {}).get("missing_docs")
                or rmap.get(i.get("rule_id"), {}).get("external_docs")
            )
            or i.get("verdict") != "Đạt",
        ),
        (
            "V2.12",
            "nhóm G (áp dụng 'Mới, Nâng cấp') không được N/A",
            lambda i: rmap.get(i.get("rule_id"), {}).get("applies_to")
            != "Mới, Nâng cấp"
            or i.get("verdict") != "N/A",
        ),
    ]

    checks = [
        ("V2.1", "valid JSON array", True),
        (
            "V2.2",
            f"length={len(resp)}=={ctx['total_rules']}",
            len(resp) == ctx["total_rules"],
        ),
        (
            "V2.5",
            "rule_id duy nhất, khớp urd_context",
            len({i.get("rule_id") for i in resp}) == len(resp)
            and {i.get("rule_id") for i in resp} == set(rmap),
        ),
    ]
    for vid, desc, cond in rules_checks:
        bad = fails(cond)
        checks.append(
            (
                vid,
                desc + (f" — lỗi: {', '.join(map(str, bad[:8]))}" if bad else ""),
                not bad,
            )
        )
    checks.sort(key=lambda c: int(c[0].split(".")[1]))
    return _print_checks(checks, "GATE 2")


def gate3(report_dir: str) -> bool:
    """Gate 3: 5 file báo cáo (+ xlsx nếu có template)."""
    suffixes = (
        "_result.json",
        "_claims.json",
        "_report.md",
        "_gap_matrix.md",
        "_gap_list.md",
    )
    try:
        files = os.listdir(report_dir)
    except Exception as e:
        print(f"  V3.1: FAIL — cannot list: {e}")
        print("GATE 3: FAIL")
        return False

    found = {suf: [f for f in files if f.endswith(suf)] for suf in suffixes}
    checks = [("V3.1", f"có {s}", bool(fs)) for s, fs in found.items()]
    for f in found["_result.json"]:
        try:
            data = _load(Path(report_dir) / f)
            checks.append(
                (
                    "V3.2",
                    f"{f}: total={data['total']}==results={len(data['results'])}",
                    data["total"] == len(data["results"]),
                )
            )
            checks.append(
                (
                    "V3.3",
                    f"{f}: có conclusion={data.get('conclusion')!r}",
                    bool(data.get("conclusion")),
                )
            )
        except Exception as e:
            checks.append(("V3.2", f"{f} invalid: {e}", False))
    for f in found["_report.md"]:
        sz = os.path.getsize(Path(report_dir) / f)
        checks.append(("V3.4", f"{f} size={sz}>500", sz > 500))
    return _print_checks(checks, "GATE 3")


def _print_checks(checks: list, gate_name: str) -> bool:
    ok = True
    for vid, desc, passed in checks:
        print(f"  {vid}: {'PASS' if passed else 'FAIL'} — {desc}")
        ok = ok and bool(passed)
    print(f"{gate_name}: {'PASS' if ok else 'FAIL'}")
    return ok


def main():
    if len(sys.argv) < 3 or sys.argv[1] not in ("gate1", "gate2", "gate3"):
        print("Usage: python verify.py <gate1|gate2|gate3> <dir>")
        sys.exit(1)
    ok = {"gate1": gate1, "gate2": gate2, "gate3": gate3}[sys.argv[1]](sys.argv[2])
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
