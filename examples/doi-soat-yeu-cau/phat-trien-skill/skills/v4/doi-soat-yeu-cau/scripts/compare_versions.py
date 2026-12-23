#!/usr/bin/env python3
"""compare_versions.py - so sánh các phiên bản code trong một "họ" (base/v2/v3...).

Hai phần:
  A) SO SÁNH CƠ HỌC (không LLM): hàm chỉ có ở mỗi bản, chênh LOC, chênh số lời gọi SP,
     mã SQL chỉ có ở một bản -> suy ra khác biệt tính năng tổng quan.
  B) REVIEW BẰNG OCR + CLAUDE CLI (tùy chọn): lấy luật review từ `ocr delegate rule`
     (không cần API key) rồi để `claude -p` (claude CLI) đọc diff + tóm tắt:
     khác biệt tính năng và các vấn đề code của từng bản.
     `ocr delegate rule` cần một git repo; nếu source không phải git, module tự tạo một
     repo git TẠM chứa các file cần lấy luật, chạy OCR, rồi XOÁ repo tạm (xem ocr_rules()).

Dùng qua: ds.py compare --src SRC --out OUT [--ocr] [--only <từ_khóa>]
Đọc OUT/variants.json (phải chạy `ds.py variants` trước). Ghi OUT/version_compare.json.
"""

from __future__ import annotations

import difflib
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

FUNC_RE = re.compile(r"function\s+([A-Za-z_$][\w$]*)\s*\(")
FUNC_RE2 = re.compile(r"([A-Za-z_$][\w$]*)\s*[:=]\s*function\b")
SQL_CODE = re.compile(
    r"""["']([A-Z][A-Z0-9]{2,}\.[A-Za-z0-9]{1,4})["']"""
)  # mã SQL/SP dạng "ABC123.10"


def _read(p: Path) -> str:
    try:
        return p.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return ""


def funcs(txt: str) -> set:
    return set(FUNC_RE.findall(txt)) | set(FUNC_RE2.findall(txt))


def feature_summary(only_a, only_b, sql_only_a, sql_only_b, loc_a, loc_b) -> str:
    bits = []
    if only_b:
        bits.append(
            f"Bản so sánh có thêm {len(only_b)} hàm"
            + (f" (vd {', '.join(sorted(only_b)[:4])})" if only_b else "")
        )
    if only_a:
        bits.append(f"Bản đang dùng có {len(only_a)} hàm không còn ở bản so sánh")
    if sql_only_b:
        bits.append(
            f"thêm {len(sql_only_b)} mã SQL/SP (vd {', '.join(sql_only_b[:4])})"
        )
    if sql_only_a:
        bits.append(f"bỏ {len(sql_only_a)} mã SQL/SP")
    bits.append(f"LOC {loc_a}→{loc_b} ({'+' if loc_b>=loc_a else ''}{loc_b-loc_a})")
    return "; ".join(bits)


def ocr_rules(src: Path, files: list[str], timeout: int = 90) -> str:
    """Luật review OCR cho các file (không cần LLM, không cần API key).

    `ocr delegate rule` đòi hỏi một git repo. Nếu source không phải git, ta tạo một
    repo git TẠM, copy các file cần lấy luật vào đó, init+commit, chạy ocr, rồi XOÁ repo tạm.
    Trả rỗng nếu không lấy được luật (OCR sẽ fallback sang kiến thức review chung)."""
    paths = [src / f for f in files if (src / f).is_file()]
    if not paths:
        return ""
    # Nếu đang ở trong git repo thì chạy trực tiếp (nhanh hơn, không cần tạo tạm).
    try:
        inrepo = (
            subprocess.run(
                ["git", "rev-parse", "--is-inside-work-tree"],
                cwd=src,
                capture_output=True,
                text=True,
                timeout=15,
            ).stdout.strip()
            == "true"
        )
    except Exception:
        inrepo = False
    if inrepo:
        try:
            p = subprocess.run(
                ["ocr", "delegate", "rule", *files],
                cwd=src,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            return p.stdout.strip() if p.returncode == 0 else ""
        except Exception:
            return ""
    # Repo git tạm, tự xoá sau khi dùng.
    tmp = tempfile.mkdtemp(prefix="doisoat_ocr_")
    try:
        rels = []
        for i, pth in enumerate(paths):
            rel = f"f{i}_{pth.name}"
            shutil.copyfile(pth, Path(tmp) / rel)
            rels.append(rel)
        g = ["git", "-c", "user.email=doisoat@local", "-c", "user.name=doisoat"]
        run = lambda c: subprocess.run(
            c, cwd=tmp, capture_output=True, text=True, timeout=timeout
        )
        if run(["git", "init", "-q"]).returncode != 0:
            return ""
        run(g + ["add", "-A"])
        run(g + ["commit", "-q", "-m", "tmp"])
        p = run(["ocr", "delegate", "rule", *rels])
        return p.stdout.strip() if p.returncode == 0 else ""
    except Exception:
        return ""
    finally:
        shutil.rmtree(tmp, ignore_errors=True)  # luôn xoá repo tạm


def unified_diff(src: Path, fa: str, fb: str, max_lines: int = 400) -> str:
    a = _read(src / fa).splitlines()
    b = _read(src / fb).splitlines()
    d = list(difflib.unified_diff(a, b, fa, fb, n=2, lineterm=""))
    if len(d) > max_lines:
        d = d[:max_lines] + [f"... (diff cắt bớt, còn {len(d) - max_lines} dòng)"]
    return "\n".join(d)


def review_pair_via_claude(
    src: Path,
    fa: str,
    fb: str,
    only_a,
    only_b,
    rules: str,
    model: str | None = None,
    timeout: int = 300,
) -> dict:
    """Gọi claude CLI (claude -p) đóng vai reviewer theo luật OCR, so sánh 2 bản."""
    diff = unified_diff(src, fa, fb)
    rules_txt = (rules[:3000] + " …") if len(rules) > 3000 else rules
    prompt = f"""Bạn là reviewer của OpenCodeReview. Đây là HAI phiên bản song song của cùng một màn hình/mô-đun trong một ứng dụng (mã nguồn).
Bản đang dùng = {fa}
Bản so sánh = {fb}
Hàm chỉ có ở bản đang dùng: {', '.join(sorted(only_a)[:30]) or '(không)'}
Hàm chỉ có ở bản so sánh: {', '.join(sorted(only_b)[:30]) or '(không)'}

Luật review (OCR):
{rules_txt or '(không lấy được luật OCR; dùng kiến thức review chung)'}

Diff rút gọn (Bản đang dùng -> Bản so sánh):
{diff}

QUAN TRỌNG: Luôn gọi hai phiên bản là "Bản đang dùng" và "Bản so sánh". KHÔNG gọi là A/B, bản trước/bản sau, hay bất kỳ tên nào khác.

Hãy trả lời NGẮN GỌN bằng tiếng Việt, đúng 3 mục:
(A) KHÁC BIỆT TÍNH NĂNG TỔNG QUAN giữa hai bản (2-4 gạch đầu dòng).
(B) VẤN ĐỀ CODE đáng chú ý (bug, trùng lặp, bảo mật, chất lượng) - nêu rõ ở "Bản đang dùng" hay "Bản so sánh" (tối đa 5 gạch đầu dòng, mỗi dòng <160 ký tự). Nếu không thấy vấn đề, ghi "Không thấy vấn đề nổi bật".
(C) TÓM TẮT CHO NGƯỜI NGHIỆP VỤ (2-4 câu ngắn, KHÔNG dùng tên hàm/biến/file/stored procedure/mã SQL, chỉ nói chức năng nghiệp vụ bị ảnh hưởng và rủi ro nếu có). Ví dụ: "Bản so sánh bỏ bước quy đổi đơn vị khi tính thành tiền, có thể dẫn đến sai số tiền trên phiếu." """
    cmd = ["claude", "-p", prompt]
    if model:
        cmd[1:1] = ["--model", model]
    try:
        p = subprocess.run(
            cmd, cwd=src, capture_output=True, text=True, timeout=timeout
        )
        if p.returncode != 0:
            return {
                "ok": False,
                "text": f"[claude CLI lỗi: {(p.stderr or p.stdout)[:200].strip()}]",
            }
        return {"ok": True, "text": p.stdout.strip()}
    except Exception as e:
        return {"ok": False, "text": f"[không gọi được claude CLI: {e}]"}


def _is_err(s: str | None) -> bool:
    """code_issues coi như CHƯA có / lỗi (cần chạy lại) khi rỗng, quá ngắn, hoặc là thông báo lỗi."""
    s = s or ""
    return (
        len(s) < 200 or "claude CLI lỗi" in s or "limit" in s.lower() or "giới hạn" in s
    )


def compare(
    variants_data: dict,
    src: Path,
    only: str | None = None,
    run_ocr: bool = False,
    model: str | None = None,
    max_families: int | None = None,
    prior: dict | None = None,
) -> dict:
    fams = variants_data.get("families", [])
    if only:
        fams = [f for f in fams if only.lower() in (f["base"] + " " + f["dir"]).lower()]
    # bỏ trùng theo (base, số bản) để tránh lặp bản build out/artifacts: giữ bản ở thư mục ngắn nhất
    seen = {}
    for f in fams:
        k = (f["base"], f["n_variants"])
        if k not in seen or len(f["dir"]) < len(seen[k]["dir"]):
            seen[k] = f
    fams = sorted(seen.values(), key=lambda x: x["dir"])
    if max_families:
        fams = fams[:max_families]

    out_families = []
    for f in fams:
        vs = {v["version"]: v for v in f["variants"]}
        # bản mốc để so: ưu tiên bản đang triển khai đầu tiên, không thì 'base', không thì bản đầu
        deployed = f.get("deployed_versions") or []
        anchor = (
            deployed[0]
            if deployed
            else ("base" if "base" in vs else f["variants"][0]["version"])
        )
        a = vs[anchor]
        txt_a = _read(src / a["file"])
        fa_funcs, sql_a = funcs(txt_a), set(a.get("sql_codes") or [])
        pairs = []
        for lab, b in vs.items():
            if lab == anchor:
                continue
            txt_b = _read(src / b["file"])
            fb_funcs, sql_b = funcs(txt_b), set(b.get("sql_codes") or [])
            only_a, only_b = sorted(fa_funcs - fb_funcs), sorted(fb_funcs - fa_funcs)
            sql_only_a, sql_only_b = sorted(sql_a - sql_b), sorted(sql_b - sql_a)
            pair = {
                "a": anchor,
                "a_file": a["file"],
                "a_deployed": not a["orphan"],
                "b": lab,
                "b_file": b["file"],
                "b_deployed": not b["orphan"],
                "b_orphan": b["orphan"],
                "only_a": only_a,
                "only_b": only_b,
                "common_funcs": len(fa_funcs & fb_funcs),
                "loc_a": a["loc"],
                "loc_b": b["loc"],
                "sp_a": a.get("sp_calls"),
                "sp_b": b.get("sp_calls"),
                "sql_only_a": sql_only_a,
                "sql_only_b": sql_only_b,
                "feature_summary": feature_summary(
                    only_a, only_b, sql_only_a, sql_only_b, a["loc"], b["loc"]
                ),
                "code_issues": None,
            }
            if run_ocr:
                pr = (prior or {}).get((f["base"], anchor, lab))
                if pr is not None and not _is_err(
                    pr
                ):  # --resume: giữ review cũ còn tốt
                    pair["code_issues"] = pr
                    pair["ocr_rules_loaded"] = True
                    pair["reused"] = True
                else:
                    rules = ocr_rules(src, [a["file"], b["file"]])
                    res = review_pair_via_claude(
                        src, a["file"], b["file"], only_a, only_b, rules, model
                    )
                    pair["code_issues"] = res["text"]
                    pair["ocr_rules_loaded"] = bool(rules)
            pairs.append(pair)
        out_families.append(
            {
                "base": f["base"],
                "dir": f["dir"],
                "anchor": anchor,
                "deployed_versions": deployed,
                "recommended": f["recommended"],
                "flags": f["flags"],
                "pairs": pairs,
            }
        )
    return {"families": out_families, "ocr": run_ocr}


def _pct_change(a: int, b: int) -> str:
    if not a or not b:
        return ""
    pct = (b - a) / a * 100
    if abs(pct) < 5:
        return "Độ dài code gần như bằng nhau."
    return f"Bản so sánh {'dài hơn' if pct > 0 else 'ngắn hơn'} khoảng {abs(pct):.0f}% so với bản đang dùng."


def plain_summary(p: dict) -> str:
    """Tóm tắt khác biệt bằng câu đơn giản, không dùng thuật ngữ kỹ thuật."""
    parts = []
    if p["only_b"]:
        parts.append(
            f"Bản so sánh có thêm {len(p['only_b'])} xử lý mà bản đang dùng không có."
        )
    if p["only_a"]:
        parts.append(
            f"Bản so sánh không còn {len(p['only_a'])} xử lý có ở bản đang dùng."
        )
    if p["sql_only_b"]:
        parts.append(
            f"Bản so sánh dùng thêm {len(p['sql_only_b'])} truy vấn/thủ tục dữ liệu mới."
        )
    if p["sql_only_a"]:
        parts.append(f"Bản so sánh bỏ {len(p['sql_only_a'])} truy vấn/thủ tục dữ liệu.")
    if not parts:
        parts.append("Chức năng gần như giống nhau.")
    size = _pct_change(p["loc_a"], p["loc_b"])
    if size:
        parts.append(size)
    if p.get("b_orphan"):
        parts.append(
            "Lưu ý: bản so sánh không được menu nào gọi tới, có thể đã không còn dùng."
        )
    return "\n".join(parts)


def _names(items: list, limit: int = 10) -> str:
    if not items:
        return "Không có"
    shown = items[:limit]
    more = f"\n… và {len(items) - limit} mục khác" if len(items) > limit else ""
    return "\n".join(shown) + more


def _split_review(text: str) -> tuple[str, str]:
    """Tach review thanh (phan ky thuat cho dev, phan tom tat cho nghiep vu)."""
    if not text:
        return "", ""
    m = re.search(
        r"(?:^|\n)\s*(?:\*{0,2})\s*(?:\(?C\)?|##?\s*\(?C\)?)\s*(?:\*{0,2})[^\n]*\n",
        text,
        re.IGNORECASE,
    )
    if m:
        tech = text[: m.start()].strip()
        biz = text[m.end() :].strip()
        biz = re.sub(r'^TÓM TẮT[^"\n]*\n?', "", biz, flags=re.IGNORECASE).strip()
        return tech, biz
    return text, ""


def to_rows(data: dict) -> list:
    """Dòng cho tab Excel 'So sánh phiên bản' - viết cho người nghiệp vụ, không rành code."""
    rows = []
    for f in data["families"]:
        rec = f.get("recommended") or ""
        for p in f["pairs"]:
            a_state = "đang dùng" if p["a_deployed"] else "chưa thấy menu nào dùng"
            b_state = "đang dùng" if p["b_deployed"] else "chưa thấy menu nào dùng"
            tech_review, biz_review = _split_review(p.get("code_issues") or "")
            rows.append(
                [
                    f["base"],
                    "Bản đang dùng: “%s” (%s)\nBản so sánh: “%s” (%s)"
                    % (p["a"], a_state, p["b"], b_state),
                    plain_summary(p),
                    _names(p["only_b"]),
                    _names(p["only_a"]),
                    f"{p['loc_a']} → {p['loc_b']} dòng code",
                    biz_review,
                    (
                        "Nên đối soát theo bản “%s” (bản đầy đủ nhất)." % rec
                        if rec
                        else "Chưa đủ dữ liệu để gợi ý bản nên dùng."
                    ),
                    tech_review,
                ]
            )
    return rows


TAB_HEADERS = [
    "Nhóm màn hình",
    "So sánh giữa các bản",
    "Tóm tắt khác biệt",
    "Chỉ có ở bản so sánh (bản đang dùng không có)",
    "Chỉ có ở bản đang dùng (bản so sánh không còn)",
    "Độ dài code",
    "Nhận xét cho nghiệp vụ",
    "Nên dùng bản nào",
    "Chi tiết kỹ thuật (cho dev)",
]
TAB_WIDTHS = [22, 38, 50, 40, 40, 16, 60, 32, 60]
