"""Bước 0b: Kiểm tra chính tả URD (tiêu chí URD-A14) bằng Hunspell (spylls) + từ điển hunspell-vi và en_US.

Usage:
    python spellcheck.py <output_dir> [--doc urd]

Đọc <output_dir>/raw_<doc>.json (do extract.py sinh), ghi <output_dir>/spellcheck.json.
Công cụ chỉ đánh dấu từ không có trong từ điển; agent ở bước 2 lọc báo nhầm (tên riêng, thuật ngữ).
Không bắt được lỗi sai thành một từ có nghĩa (vd "bản mật" thay "bảo mật").
"""

from __future__ import annotations
import re
import sys
import json
import time
import argparse
import unicodedata
from collections import OrderedDict
from functools import cache
from importlib import metadata
from itertools import islice
from pathlib import Path

try:
    from spylls.hunspell import Dictionary
except ImportError:  # báo khi dùng (agent import module này ở mọi bước)
    Dictionary = None

DICT_DIR = Path(__file__).resolve().parent.parent / "references" / "dict"
WHITELIST_FILE = DICT_DIR / "whitelist.txt"
TOKEN = re.compile(r"\w[\w.@/:'’\-]*\w|\w")
# Biểu mẫu: ô mô tả yêu cầu kết thúc bằng "Tham chiếu: US-xx · <endpoint, mã kỹ thuật>" — không kiểm chính tả phần này.
TECH_REF = re.compile(r"Tham chiếu\s*:.*", re.S)
CONTEXT = 40
MAX_OCCURRENCES = 5
MAX_SUGGEST = 30
SUGGEST_BUDGET_S = 20


def _nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def _load_whitelist() -> set[str]:
    if not WHITELIST_FILE.exists():
        return set()
    lines = WHITELIST_FILE.read_text(encoding="utf-8").splitlines()
    return {
        _nfc(w.strip()).lower()
        for w in lines
        if w.strip() and not w.lstrip().startswith("#")
    }


def _glossary_terms(raw: dict) -> set[str]:
    """Thuật ngữ, viết tắt trong bảng 'Giải thích từ ngữ' — không tính là lỗi chính tả."""
    terms = set()
    for t in raw["tables"]:
        if not t["data"] or not t["data"][0]:
            continue
        head = " ".join(t["data"][0]).lower()
        if "thuật ngữ" in head or "viết tắt" in head:
            for row in t["data"][1:]:
                if row:
                    terms.update(w.lower() for w in TOKEN.findall(_nfc(row[0])))
    return terms


def _segments(raw: dict):
    """(vị trí, text) theo thứ tự tài liệu: header/footer, đoạn văn, ô bảng. Bỏ dòng mục lục."""
    for hf in raw.get("header_footer", []):
        yield f"[Header/Footer] section {hf['section']}", hf["text"]

    first_h1 = raw.get("first_heading1_index")
    heading_at, current = {}, "(phần đầu tài liệu)"
    for p in raw["paragraphs"]:
        style = p["style"] or ""
        if p["text"] and (style.startswith("Heading") or style == "Title"):
            current = p["text"]
        elif first_h1 and p["index"] < first_h1:
            current = "(phần đầu tài liệu)"
        heading_at[p["index"]] = current

    tables_after = {}
    for t in raw["tables"]:
        tables_after.setdefault(t["after_paragraph"] or 0, []).append(t)

    def table_segments(tables):
        for t in tables:
            mục = heading_at.get(t["after_paragraph"] or 0, "(phần đầu tài liệu)")
            for r, row in enumerate(t["data"], 1):
                prev = None
                for c, cell in enumerate(row, 1):
                    if cell and cell != prev:  # python-docx lặp text ô gộp
                        yield f"[Mục {mục}] Bảng {t['table_index']} dòng {r} cột {c}", cell
                    prev = cell

    yield from table_segments(tables_after.get(0, []))
    for p in raw["paragraphs"]:
        if p["text"] and not (p["style"] or "").lower().startswith("toc"):
            yield f"[Mục {heading_at[p['index']]}] Đoạn {p['index']}", p["text"]
        yield from table_segments(tables_after.get(p["index"], []))


@cache
def _dictionaries():
    """Ba từ điển (nạp chậm vài giây): nạp một lần cho cả tiến trình (agent chạy nhiều lượt)."""
    return tuple(
        Dictionary.from_files(str(DICT_DIR / name))
        for name in ("vi-DauMoi", "vi-DauCu", "en_US")
    )


def check(raw: dict) -> dict:
    vi_moi, vi_cu, en = _dictionaries()
    glossary = _glossary_terms(raw)
    skip = glossary | _load_whitelist()

    flagged: "OrderedDict[str, dict]" = OrderedDict()
    abbreviations: dict[str, int] = {}
    tone = {"kieu_moi": {}, "kieu_cu": {}}
    stats = {
        "words_checked": 0,
        "skipped_code_or_identifier": 0,
        "skipped_glossary_or_whitelist": 0,
    }

    def judge(word: str, at: str, text: str, start: int):
        if len(word) < 2:
            return
        if word.lower() in skip:
            stats["skipped_glossary_or_whitelist"] += 1
            return
        stats["words_checked"] += 1
        moi, cu = vi_moi.lookup(word), vi_cu.lookup(word)
        if moi or cu:
            if moi != cu:
                bucket = tone["kieu_moi" if moi else "kieu_cu"]
                bucket[word.lower()] = bucket.get(word.lower(), 0) + 1
            return
        if en.lookup(word):
            return
        if word.isupper():
            abbreviations[word] = abbreviations.get(word, 0) + 1
            return
        if any(ch.isupper() for ch in word[1:]):  # camelCase, PdM, AngularJS
            stats["skipped_code_or_identifier"] += 1
            return
        item = flagged.setdefault(
            word,
            {
                "word": word,
                "count": 0,
                "maybe_proper_noun": word[0].isupper(),
                "suggestions": [],
                "occurrences": [],
            },
        )
        item["count"] += 1
        if len(item["occurrences"]) < MAX_OCCURRENCES:
            ctx = text[max(0, start - CONTEXT) : start + len(word) + CONTEXT].replace(
                "\n", " "
            )
            item["occurrences"].append({"at": at, "context": ctx})

    for at, text in _segments(raw):
        text = TECH_REF.sub("", _nfc(text))
        for m in TOKEN.finditer(text):
            token = m.group()
            if any(ch.isdigit() for ch in token) or any(ch in token for ch in "_@/:."):
                stats["skipped_code_or_identifier"] += 1
                continue
            offset = m.start()
            for part in re.split(r"[-'’]", token):
                if part:
                    judge(part, at, text, offset + token.find(part))

    words = list(flagged.values())
    words.sort(key=lambda w: (w["maybe_proper_noun"], -w["count"]))
    deadline = time.monotonic() + SUGGEST_BUDGET_S
    for item in [w for w in words if not w["maybe_proper_noun"]][:MAX_SUGGEST]:
        if time.monotonic() > deadline:
            break
        word = item["word"]
        source = (
            en if word.isascii() else vi_moi
        )  # spylls suggest chậm: chỉ hỏi một từ điển
        item["suggestions"] = list(islice(source.suggest(word), 4))

    mixed = bool(tone["kieu_moi"]) and bool(tone["kieu_cu"])
    top = lambda d: dict(sorted(d.items(), key=lambda kv: -kv[1])[:15])
    return {
        "stats": {
            **stats,
            "flagged_unique": len(words),
            "flagged_occurrences": sum(w["count"] for w in words),
        },
        "flagged": words,
        "tone_style": {
            "mixed": mixed,
            "note": "Kiểu mới: dấu trên nguyên âm chính (hoá, tuỳ); kiểu cũ: hóa, tùy. Một tài liệu nên dùng một kiểu.",
            "kieu_moi_count": sum(tone["kieu_moi"].values()),
            "kieu_cu_count": sum(tone["kieu_cu"].values()),
            "kieu_moi_examples": top(tone["kieu_moi"]),
            "kieu_cu_examples": top(tone["kieu_cu"]),
        },
        "abbreviations_not_in_glossary": [
            {"abbr": a, "count": n}
            for a, n in sorted(abbreviations.items(), key=lambda kv: -kv[1])
        ],
        "glossary_terms": len(glossary),
    }


def run(output_dir: str | Path, doc: str = "urd") -> dict:
    """Kiểm <output_dir>/raw_<doc>.json, ghi và trả nội dung spellcheck.json."""
    if Dictionary is None:
        raise ImportError("thiếu thư viện spylls — chạy: pip install spylls")
    out = Path(output_dir)
    raw_file = out / f"raw_{doc}.json"
    if not raw_file.exists():
        raise FileNotFoundError(f"không có {raw_file} — chạy extract.py trước")
    raw = json.loads(raw_file.read_text(encoding="utf-8"))
    result = {
        "tool": f"spylls {metadata.version('spylls')} + hunspell-vi (vi-DauMoi, vi-DauCu) + en_US (LibreOffice)",
        "doc": doc.upper(),
        "file_name": raw.get("file_name", ""),
        "limitation": "Chỉ kiểm từng âm tiết/từ có trong từ điển; không bắt lỗi sai thành từ có nghĩa (vd 'bản mật').",
        **check(raw),
    }
    (out / "spellcheck.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return result


def main():
    ap = argparse.ArgumentParser(
        description="Kiểm tra chính tả URD bằng spylls + hunspell-vi"
    )
    ap.add_argument("output_dir")
    ap.add_argument(
        "--doc", default="urd", help="raw_<doc>.json cần kiểm (mặc định urd)"
    )
    args = ap.parse_args()
    try:
        result = run(args.output_dir, args.doc)
    except (ImportError, FileNotFoundError) as e:
        print(f"ERROR: {e}")
        sys.exit(2)
    s, ts = result["stats"], result["tone_style"]
    print(
        f"Spellcheck {result['doc']}: {s['words_checked']} từ đã kiểm, {s['flagged_unique']} từ nghi lỗi "
        f"({s['flagged_occurrences']} lần), {len(result['abbreviations_not_in_glossary'])} viết tắt ngoài bảng thuật ngữ, "
        f"kiểu bỏ dấu {'LẪN LỘN' if ts['mixed'] else 'thống nhất'} "
        f"(mới {ts['kieu_moi_count']} / cũ {ts['kieu_cu_count']}) → spellcheck.json"
    )


if __name__ == "__main__":
    main()
