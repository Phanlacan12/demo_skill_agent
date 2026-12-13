#!/usr/bin/env python3
"""variants.py - xác định các phiên bản màn hình/mô-đun và chi nhánh triển khai,
rồi chọn phiên bản code "đầy đủ nhất" để đối soát với SRS. Không cần LLM.

Vấn đề giải quyết: nhiều hệ thống lớn giữ song song nhiều bản của cùng một màn hình/mô-đun
(VD foo.js, foo_v2.js, foo_new.js). Cấu hình điều hướng (menu/route) ở mỗi nơi triển khai
trỏ tới một bản khác nhau; có bản không nơi nào trỏ tới (mồ côi, nghi code chết). Nếu đối
soát nhầm bản, kết luận Thiếu/Lệch sẽ sai.

Các heuristic nhận dạng điều hướng/khung gọi SP có thể khác nhau theo codebase; chỉnh qua
biến môi trường (xem các hằng bên dưới) mà không sửa code. Mặc định là các mẫu phổ biến,
KHÔNG gắn với một dự án cụ thể.

Module này:
  1) Gom file code thành "họ phiên bản" theo tên gốc (bỏ hậu tố _v2, _130, _new...).
  2) Quét menu/cấu hình để biết mỗi CHI NHÁNH trỏ tới bản nào (và tham số mode).
  3) Chấm độ đầy đủ mỗi bản (số symbol trong graph, số dòng, mtime, ?version= trong .htm).
  4) Khuyến nghị bản chuẩn để đối soát + liệt kê bản mồ côi (nghi chết) + các cờ cảnh báo.

Dùng: ds.py variants --src SRC --out OUT        (xem thêm wrapper trong ds.py)
Xuất: OUT/variants.json (máy đọc) và OUT/variants.md (người đọc).
"""

from __future__ import annotations

import json
import os
import re
import time
from collections import defaultdict
from pathlib import Path

# Thư mục/tên không phải màn hình nghiệp vụ (thư viện, build, đồ thị...) -> bỏ qua.
SKIP_DIR = re.compile(
    r"(^|/)(node_modules|graphify-out|dist|build|\.git|vendor|libs?|plugins?|assets)(/|$)",
    re.I,
)
SKIP_FILE = re.compile(
    r"(\.min\.|jquery|bootstrap|moment|codemirror|pdf\.?worker|xlsx|jszip|filerobot)",
    re.I,
)

# Hậu tố phiên bản nhận dạng được (strip để lấy tên gốc chung của họ).
VER_WORD = re.compile(
    r"_(?:v|ver|version)\d+$"  # _v2 _ver3 _version10
    r"|_(?:new|old|bak|backup|cu|copy|test|tmp|temp|fix|final|draft|clone|moi|cũ|cu)$"
    r"|_\d{6,8}$",  # _230628 (ngày) / _20240101
    re.I,
)
VER_NUM_TAIL = re.compile(
    r"(?<=[a-z])\d{2,4}$"
)  # toolxml130 -> toolxml (chỉ khi trước số là chữ thường)

# Tham chiếu điều hướng trong file menu/route: ví dụ ?func=<path>/<MANHINH>&param=...
# Mẫu mặc định là query-param 'func=' phổ biến; chỉnh qua DOISOAT_NAV_RE nếu codebase dùng cách khác.
NAV_FUNC = re.compile(
    os.environ.get("DOISOAT_NAV_RE", r"""func=([^"'&\s)]+)((?:&[\w.]+=[^"'&\s)]+)*)""")
)
# <script src="..../<TÊN>_v2.js?version=...">  -> trang nạp đúng bản .js nào
SCRIPT_SRC = re.compile(r"""src=["'][^"']*?/([A-Za-z0-9_]+)\.js""")
# chuỗi cache-busting phiên bản trong thẻ script: ?version=123 hoặc ?v=123
HTM_VER = re.compile(r"""\?(?:version|v)=(\d+)""")
# Dấu hiệu "logic nằm ở stored procedure / DB" (heuristic chung; chỉnh qua DOISOAT_SPCALL_RE).
# Mặc định bắt các động từ gọi thủ tục phổ biến: call/exec/execute/callproc/sp_...
SP_CALL = re.compile(
    os.environ.get(
        "DOISOAT_SPCALL_RE",
        r"\b(?:call|exec|execute|callproc|call_sp|callprocedure|storedproc|sp_)\w*",
    ),
    re.I,
)
# Mã định danh câu lệnh SQL/SP dạng "ABC123.10" (chuỗi hoa + dấu chấm + hậu tố ngắn).
SQL_CODE = re.compile(r"""["']([A-Z][A-Z0-9]{2,}\.[A-Za-z0-9]{1,4})["']""")


def is_screen_file(rel: str) -> bool:
    return not SKIP_DIR.search(rel) and not SKIP_FILE.search(rel)


def family_base(stem: str) -> str:
    """Tên gốc của họ phiên bản: bỏ các hậu tố _v2/_new/_230628/130... (có thể chồng)."""
    s = stem
    while True:
        s2 = VER_WORD.sub("", s)
        if s2 == s:
            break
        s = s2
    s = VER_NUM_TAIL.sub("", s)
    return s


def version_label(stem: str, base: str) -> str:
    if stem == base:
        return "base"
    return stem[len(base) :].lstrip("_") or "base"


def branch_id(menu_rel: str) -> str:
    """Chi nhánh = file menu. Nhiều hệ đặt tên <id>_<n>_<lang>.js -> lấy làm nhãn ngắn."""
    name = Path(menu_rel).stem
    return name


def is_menu_file(rel: str) -> bool:
    """File cấu hình điều hướng (menu/route). Heuristic chung theo đường dẫn; chỉnh qua DOISOAT_MENU_SEGS."""
    low = rel.lower()
    segs = os.environ.get(
        "DOISOAT_MENU_SEGS", "/menu/,/menus/,/nav/,/route,/router"
    ).split(",")
    return any(s and s in low for s in segs)


def walk(src: Path):
    for p in src.rglob("*"):
        if not p.is_file():
            continue
        rel = p.relative_to(src).as_posix()
        if SKIP_DIR.search(rel):
            continue
        yield p, rel


def read(p: Path) -> str:
    try:
        return p.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return ""


def scan(src: Path, idx=None) -> dict:
    """Trả về cấu trúc họ phiên bản + bản đồ chi nhánh. idx (CodeIndex) tùy chọn để đếm symbol."""
    # 1) Thu thập file .js/.htm theo (thư mục, tên gốc)
    fam: dict[tuple[str, str], dict[str, dict]] = defaultdict(
        dict
    )  # (dir, base) -> {label: {...}}
    js_by_stem: dict[str, str] = {}  # stem -> rel path (.js)  để menu tra ra file
    nav: list[tuple[str, str, str]] = []  # (screen_stem, branch_or_src, modes)

    for p, rel in walk(src):
        ext = p.suffix.lower()
        if ext in (".js", ".htm", ".html") and is_screen_file(rel):
            stem = p.stem
            base = family_base(stem)
            d = str(Path(rel).parent)
            slot = fam[(d, base)].setdefault(
                version_label(stem, base), {"dir": d, "base": base}
            )
            if ext == ".js":
                slot["js"] = rel
                js_by_stem[stem] = rel
            else:
                slot["htm"] = rel

    # 2) Quét điều hướng: menu (func=) để biết chi nhánh; .htm (<script src>) để biết htm nạp bản js nào
    htm_loads: dict[str, str] = {}  # htm stem -> js stem thực sự nạp
    for p, rel in walk(src):
        ext = p.suffix.lower()
        low = rel.lower()
        if ext in (".js", ".jsp") and (is_menu_file(rel) or ext == ".jsp"):
            txt = read(p)
            if "func=" not in txt:
                continue
            br = branch_id(rel) if is_menu_file(rel) else f"jsp:{Path(rel).name}"
            for m in NAV_FUNC.finditer(txt):
                screen = m.group(1).rstrip("/").split("/")[-1]
                modes = m.group(2) or ""
                if screen:
                    nav.append((screen, br, modes))
        elif ext in (".htm", ".html") and is_screen_file(rel):
            txt = read(p)
            srcs = [
                s
                for s in SCRIPT_SRC.findall(txt)
                if family_base(s) == family_base(p.stem)
            ]
            if srcs:
                htm_loads[p.stem] = srcs[0]

    # screen stem -> {branches:set, modes:set, from_jsp:set}
    ref: dict[str, dict] = defaultdict(lambda: {"branches": set(), "modes": set()})
    for screen, br, modes in nav:
        r = ref[screen]
        if br.startswith("jsp:"):
            r["branches"].add(br)
        else:
            r["branches"].add(br)
        for mm in re.findall(r"&([\w.]+=[^&]+)", modes):
            r["modes"].add(mm)

    # 3) Dựng kết quả theo họ
    families = []
    canonical, orphans = [], []
    for (d, base), labels in sorted(fam.items()):
        js_variants = {lab: v for lab, v in labels.items() if "js" in v}
        if (
            len(js_variants) < 2
        ):  # không phải họ đa phiên bản -> bỏ qua (trường hợp thường)
            continue
        variants = []
        for lab, v in sorted(js_variants.items()):
            jrel = v["js"]
            jp = src / jrel
            txt = read(jp)
            loc = txt.count("\n") + 1 if txt else 0
            nsym = _symbols(idx, jrel) if idx else None
            # ?version= lấy từ .htm cùng bản (nếu có)
            hver = None
            if v.get("htm"):
                hv = HTM_VER.findall(read(src / v["htm"]))
                hver = hv[0] if hv else None
            stem = Path(jrel).stem
            r = ref.get(stem, {"branches": set(), "modes": set()})
            branches = sorted(b for b in r["branches"] if not b.startswith("jsp:"))
            jsp = sorted(b for b in r["branches"] if b.startswith("jsp:"))
            sp_hits = len(SP_CALL.findall(txt))
            sql_codes = sorted(set(SQL_CODE.findall(txt)))[:8]
            variants.append(
                {
                    "version": lab,
                    "file": jrel,
                    "htm": v.get("htm"),
                    "loc": loc,
                    "bytes": jp.stat().st_size if jp.exists() else 0,
                    "symbols": nsym,
                    "htm_version": hver,
                    "mtime": (
                        time.strftime("%Y-%m-%d", time.localtime(jp.stat().st_mtime))
                        if jp.exists()
                        else None
                    ),
                    "branches": branches,
                    "jsp_refs": jsp,
                    "modes": sorted(r["modes"]),
                    "orphan": not branches and not jsp,
                    "sp_calls": sp_hits,
                    "sql_codes": sql_codes,
                }
            )
        # completeness = symbols nếu có, không thì loc
        key = lambda x: (
            x["symbols"] if x["symbols"] is not None else x["loc"],
            x["loc"],
            x["bytes"],
        )
        most = max(variants, key=key)
        deployed = [v for v in variants if not v["orphan"]]
        # chi nhánh nào trỏ tới bản nào
        by_branch = defaultdict(list)
        for v in variants:
            for b in v["branches"]:
                by_branch[b].append(v["version"])
        flags = []
        if any(v["orphan"] for v in variants):
            flags.append("co-ban-mo-coi")
        if most["orphan"]:
            flags.append("ban-day-du-nhat-khong-trien-khai")  # fullest not deployed
        if len({tuple(sorted(vs)) for vs in by_branch.values()}) > 1:
            flags.append("chi-nhanh-dung-ban-khac-nhau")  # branch divergence
        if not deployed:
            flags.append("ca-ho-khong-duoc-trien-khai")
        if any(v["sp_calls"] for v in variants):
            flags.append(
                "logic-trong-sp-db"
            )  # evidence có thể sống trong stored procedure / DB
        # Khuyến nghị: bản ĐẦY ĐỦ NHẤT để đối soát SRS (theo yêu cầu). Nếu nó khác bản
        # đang triển khai thì vẫn chọn nó nhưng cờ cảnh báo để người dùng biết.
        rec = most
        families.append(
            {
                "base": base,
                "dir": d,
                "n_variants": len(variants),
                "variants": variants,
                "deployed_versions": [v["version"] for v in deployed],
                "most_complete": most["version"],
                "most_complete_file": most["file"],
                "recommended": rec["version"],
                "recommended_file": rec["file"],
                "by_branch": {
                    b: sorted(set(vs)) for b, vs in sorted(by_branch.items())
                },
                "flags": flags,
            }
        )
        canonical.append(rec["file"])
        orphans += [v["file"] for v in variants if v["orphan"]]

    branches = sorted({b for f in families for b in f["by_branch"]})
    return {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "families": families,
        "canonical_files": sorted(set(canonical)),
        "orphan_files": sorted(set(orphans)),
        "branches": branches,
    }


def _symbols(idx, rel: str):
    """Số symbol của file trong graph (best-effort, khớp theo đuôi đường dẫn)."""
    try:
        for sf, nodes in idx.by_file.items():
            if sf == rel or sf.endswith(rel) or rel.endswith(sf):
                return len(nodes)
    except Exception:
        pass
    return None


def cross_check(data: dict, srs_rows: list) -> list:
    """Đối chiếu dẫn chứng đã chấm với họ đa phiên bản: cảnh báo yêu cầu nào trỏ vào
    file thuộc họ nhiều bản (nhất là bản MỒ CÔI hoặc không phải bản đầy đủ nhất)."""
    fmap = {}
    for f in data["families"]:
        for v in f["variants"]:
            fmap[v["file"]] = {
                "base": f["base"],
                "version": v["version"],
                "orphan": v["orphan"],
                "recommended": f["recommended"],
                "deployed": f["deployed_versions"],
            }
    warns = []
    for r in srs_rows:
        tags = []
        for ev in r.get("evidence", []):
            info = fmap.get(ev.get("file"))
            if not info:
                continue
            t = f"{ev['file']} → họ `{info['base']}` bản `{info['version']}`"
            if info["orphan"]:
                t += " ⛔ MỒ CÔI (nghi code chết, không chi nhánh nào dùng)"
            elif info["version"] != info["recommended"]:
                t += f" ⚠ không phải bản đầy đủ nhất ('{info['recommended']}')"
            tags.append(t)
        if tags:
            warns.append(
                {
                    "id": r.get("srs_id") or r.get("urd_id"),
                    "status": r.get("status"),
                    "tags": tags,
                }
            )
    return warns


def to_md(data: dict, warnings: list | None = None) -> str:
    L = [
        "# Phiên bản code & chi nhánh triển khai\n",
        f"_Lập lúc {data['generated_at']}_\n",
        f"- Họ đa phiên bản: **{len(data['families'])}**",
        f"- Bản khuyến nghị để đối soát: **{len(data['canonical_files'])}** file",
        f"- Bản mồ côi (nghi code chết): **{len(data['orphan_files'])}** file",
        f"- Chi nhánh phát hiện qua menu: {', '.join(data['branches']) or '(không)'}\n",
    ]
    FLAG = {
        "co-ban-mo-coi": "có bản mồ côi",
        "ban-day-du-nhat-khong-trien-khai": "⚠ bản đầy đủ nhất KHÔNG được triển khai",
        "chi-nhanh-dung-ban-khac-nhau": "⚠ các chi nhánh dùng bản khác nhau",
        "ca-ho-khong-duoc-trien-khai": "⚠ cả họ không nơi nào trỏ tới",
        "logic-trong-sp-db": "logic có thể nằm ở stored procedure / DB (dẫn chứng ở lớp SP/SQL)",
    }
    for f in data["families"]:
        L.append(f"## {f['base']}  ({f['dir']})")
        if f["flags"]:
            L.append("Cảnh báo: " + "; ".join(FLAG.get(x, x) for x in f["flags"]))
        L.append("")
        L.append(
            "| Bản | File | Dòng | Symbol | ?version= | Sửa đổi | Chi nhánh trỏ tới | Mode | Mồ côi |"
        )
        L.append("|---|---|---:|---:|---|---|---|---|---|")
        for v in f["variants"]:
            mark = "★" if v["file"] == f["recommended_file"] else ""
            L.append(
                "| {}{} | {} | {} | {} | {} | {} | {} | {} | {} |".format(
                    mark,
                    v["version"],
                    v["file"],
                    v["loc"],
                    v["symbols"] if v["symbols"] is not None else "-",
                    v["htm_version"] or "-",
                    v["mtime"] or "-",
                    ", ".join(v["branches"]) or "—",
                    ", ".join(v["modes"]) or "",
                    "có" if v["orphan"] else "",
                )
            )
        L.append("")
        L.append(
            f"→ **Đối soát SRS với bản:** `{f['recommended_file']}` (đầy đủ nhất)."
        )
        if "ban-day-du-nhat-khong-trien-khai" in f["flags"]:
            dep = ", ".join(f["deployed_versions"]) or "(không)"
            L.append(
                f"  ⚠ Nhưng chi nhánh đang chạy bản: **{dep}**. Nếu nghiệm thu *đang chạy*, "
                f"đối soát thêm bản triển khai; chênh lệch giữa hai bên là tính năng làm rồi nhưng CHƯA phát hành."
            )
        if "chi-nhanh-dung-ban-khac-nhau" in f["flags"]:
            L.append(
                "  ⚠ Chi nhánh dùng bản khác nhau → một yêu cầu SRS có thể đúng ở chi nhánh này, sai ở chi nhánh kia. "
                "Nếu SRS không ghi rõ chi nhánh, đây là lệch cần làm rõ."
            )
        L.append("")
    if data["orphan_files"]:
        L.append("## Bản mồ côi (không menu/chi nhánh nào trỏ tới → nghi code chết)")
        for o in data["orphan_files"]:
            L.append(f"- `{o}`")
    if warnings:
        L.append("")
        L.append("## ⚠ CẢNH BÁO: yêu cầu đối soát dính mã nhiều phiên bản")
        L.append(
            "Các yêu cầu dưới đây có dẫn chứng trỏ vào file thuộc họ đa phiên bản. "
            "Kiểm lại xem có chấm đúng bản đang triển khai không; nếu dẫn chứng là bản MỒ CÔI thì "
            "kết luận có thể vô nghĩa (code không chạy ở đâu)."
        )
        L.append("")
        for w in warnings:
            L.append(f"- **{w['id']}** ({w['status']}):")
            for t in w["tags"]:
                L.append(f"  - {t}")
    return "\n".join(L) + "\n"
