#!/usr/bin/env python3
"""ds.py - các bước xác định (không cần LLM) cho skill đối soát URD <-> SRS <-> Code.

ds.py read  --kind urd|srs FILE --out OUT     chuyển tài liệu sang markdown: OUT/urd.md | OUT/srs.md
ds.py graph --src SRC --out OUT [--graph G]   chạy graphify, ghi OUT/state.json
ds.py candidates --out OUT [--ids S-001,...]  tìm code ứng viên cho từng yêu cầu SRS: OUT/candidates/<id>.md
ds.py verify --out OUT                        kiểm tra & chuẩn hóa các file JSON, loại dẫn chứng sai
ds.py stats --out OUT                         chỉ số giám sát phần truy vấn graph (từ OUT/trace.jsonl)
ds.py modules --out OUT                       liệt kê phân hệ & khối lượng (URD/SRS theo trường 'module')
ds.py report --out OUT                        xuất OUT/ma_tran_doi_soat.xlsx
ds.py variants --src SRC --out OUT             dò phiên bản màn hình & chi nhánh triển khai: OUT/variants.json|md
ds.py compare --src SRC --out OUT [--ocr]      so sánh code các phiên bản (tính năng + vấn đề code): OUT/version_compare.json
"""

from __future__ import annotations

import argparse
import sys
import json
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import doisoat as D  # noqa: E402

ALL_STATUSES = D.JUDGE_STATUSES + [D.ST_NONE]


def load_rows(out: Path, name: str):
    """Đọc OUT/<name>.json và mọi OUT/parts/<name>_*.json (khi chia việc cho subagent)."""
    rows, found = [], False
    for p in [out / f"{name}.json"] + sorted((out / "parts").glob(f"{name}_*.json")):
        if p.exists():
            found = True
            data = D.load_json(p)
            rows += data.get("rows", []) if isinstance(data, dict) else data
    return rows if found else None


def load_items(out: Path, key: str):
    p = out / f"{key}.json"
    if not p.exists():
        return None
    data = D.load_json(p)
    return data.get("items", []) if isinstance(data, dict) else data


def get_index(out: Path):
    sp = out / "state.json"
    if not sp.exists():
        return None
    st = D.load_json(sp)
    return D.CodeIndex(Path(st["graph"]), Path(st["src"]))


def resolve_file(name: str, idx, src: Path | None):
    """Trả về (đường dẫn chuẩn, số dòng) của một file code được dẫn chứng, hoặc None."""
    if idx and name in idx.files:
        return name, len(idx.files[name])
    bases = [Path.cwd()] + ([src, src.parent] if src else [])
    for b in bases:
        p = b / name
        if p.is_file():
            canon = name
            if (
                idx
            ):  # đưa về đúng cách viết đường dẫn trong graph để tính "Code chưa map"
                canon = next(
                    (k for k in idx.files if p.resolve().as_posix().endswith(k)), name
                )
            return canon, len(
                p.read_text(encoding="utf-8", errors="replace").splitlines()
            )
    return None


def load_trace(out: Path) -> dict:
    """Vết truy vấn graph, mỗi yêu cầu SRS giữ lần chạy mới nhất."""
    p = out / "trace.jsonl"
    if not p.exists():
        return {}
    return {
        t["id"]: t
        for t in (
            json.loads(ln)
            for ln in p.read_text(encoding="utf-8").splitlines()
            if ln.strip()
        )
    }


def compute_stats(out: Path) -> dict | None:
    """Chỉ số giám sát: graph tìm được gì, và dẫn chứng cuối cùng có nằm trong phần graph đưa ra không."""
    traces = load_trace(out)
    if not traces:
        return None
    p = out / "srs_code.json"
    data = D.load_json(p) if p.exists() else None
    judged = {r["srs_id"]: r for r in data["rows"]} if isinstance(data, dict) else {}
    overlap = lambda a, b, x, y: a <= y and x <= b
    pct = lambda n, d: f"{n / d:.0%} ({n}/{d})" if d else "chưa có dữ liệu"
    rows, via_all, ev_total, ev_hit, req_with_ev, req_hit, cited_lines = (
        [],
        Counter(),
        0,
        0,
        0,
        0,
        0,
    )
    for sid, t in traces.items():
        r = judged.get(sid)
        ev = r["evidence"] if r else []
        hit = 0
        for e in ev:
            if any(
                overlap(e["line_start"], e["line_end"], x, y)
                for x, y in t["shown"].get(e["file"], [])
            ):
                hit += 1
                srcs = {
                    v
                    for h in t["hits"]
                    if h["file"] == e["file"]
                    and overlap(e["line_start"], e["line_end"], h["line"], h["end"])
                    for v in h["via"]
                }
                via_all.update(srcs)
            for x, y in t["shown"].get(e["file"], []):
                cited_lines += max(
                    0, min(e["line_end"], y) - max(e["line_start"], x) + 1
                )
        ev_total += len(ev)
        ev_hit += hit
        if ev:
            req_with_ev += 1
            req_hit += bool(hit)
        via = sorted({v for h in t["hits"] for v in h["via"]})
        if not t["lines"]:
            remark = "Graph không tìm ra gì - xem lại từ khóa / bảng thuật ngữ"
        elif not r:
            remark = "Chưa chấm yêu cầu này"
        elif ev and not hit:
            remark = "Dẫn chứng nằm ngoài ứng viên - graph tìm trượt, Claude tự tìm"
        elif ev and hit < len(ev):
            remark = "Ứng viên đúng một phần - phải lần thêm code khác"
        elif ev:
            remark = "Ứng viên đúng"
        else:
            remark = "Có ứng viên nhưng không được dùng làm dẫn chứng"
        rows.append(
            [
                sid,
                ", ".join(t["keywords"]),
                len(t["hits"]),
                ", ".join(via),
                t["lines"],
                t["ms"],
                r["status"] if r else "",
                f"{hit}/{len(ev)}" if ev else "",
                remark,
            ]
        )
    n = len(traces)
    empty = [sid for sid, t in traces.items() if not t["lines"]]
    shown_lines = sum(t["lines"] for t in traces.values())
    summary = [
        ["Số yêu cầu SRS đã truy vấn", n],
        ["Không có ứng viên", pct(len(empty), n)],
        ["Yêu cầu có dẫn chứng nằm trong ứng viên", pct(req_hit, req_with_ev)],
        ["Dẫn chứng nằm trong ứng viên (tỷ lệ trúng)", pct(ev_hit, ev_total)],
        ["Dòng ứng viên thực sự được dẫn chứng", pct(cited_lines, shown_lines)],
        ["Dẫn chứng trúng nhờ tên symbol trong graph", via_all.get("symbol", 0)],
        ["Dẫn chứng trúng nhờ nội dung file", via_all.get("text", 0)],
        ["Dẫn chứng trúng nhờ quan hệ trong graph", via_all.get("neighbor", 0)],
        ["Số dòng code trung bình mỗi yêu cầu", round(shown_lines / n, 1)],
        [
            "Thời gian truy vấn trung bình (ms)",
            round(sum(t["ms"] for t in traces.values()) / n, 1),
        ],
    ]
    return {"summary": summary, "rows": rows, "empty": empty}


def cmd_stats(a):
    st = compute_stats(Path(a.out))
    if not st:
        raise SystemExit("Chưa có trace.jsonl - chạy 'ds.py candidates' trước.")
    for k, v in st["summary"]:
        print(f"{k:<46} {v}")
    if st["empty"]:
        print(f"\nKhông có ứng viên: {', '.join(st['empty'])}")
    bad = [r[0] for r in st["rows"] if r[8].startswith("Dẫn chứng nằm ngoài")]
    if bad:
        print(f"Graph tìm trượt (dẫn chứng nằm ngoài ứng viên): {', '.join(bad)}")
    print(
        "\nChi tiết từng yêu cầu: sheet 'Giám sát' trong file Excel (chạy report), hoặc trace.jsonl."
    )


# ----------------------------------------------------------------------------- lệnh
def cmd_read(a):
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    text = D.read_doc(Path(a.file))
    dest = out / f"{a.kind}.md"
    dest.write_text(text, encoding="utf-8")
    lines = text.count("\n") + 1
    print(f"Đã ghi {dest}: {len(text)} ký tự, {lines} dòng.")
    if len(text) > 60_000:
        print(
            "Tài liệu dài: đọc và tách yêu cầu theo từng mục lớn (hoặc chia cho subagent), đừng đọc một lượt."
        )


def cmd_graph(a):
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    src = Path(a.src).resolve()
    gp = Path(a.graph).resolve() if a.graph else D.run_graphify(src)
    D.save_json(out / "state.json", {"src": str(src), "graph": str(gp)})
    idx = D.CodeIndex(gp, src)
    print(f"Graph: {len(idx.nodes)} symbol trong {len(idx.files)} file ({gp})")
    if not idx.files:
        print("CẢNH BÁO: graph không có file code nào đọc được - kiểm tra lại --src.")


def cmd_modules(a):
    """Liệt kê phân hệ và khối lượng từng phân hệ, để quyết định có cần chia việc theo phân hệ hay không."""
    out = Path(a.out)
    urd, srs = load_items(out, "urd") or [], load_items(out, "srs") or []
    if not urd and not srs:
        raise SystemExit(
            "Chưa có urd.json/srs.json - chạy 'read' và tách yêu cầu trước."
        )
    chars = {
        k: (
            len((out / f"{k}.md").read_text(encoding="utf-8"))
            if (out / f"{k}.md").exists()
            else 0
        )
        for k in ("urd", "srs")
    }
    mods: dict[str, dict] = {}
    for kind, items in (("urd", urd), ("srs", srs)):
        for it in items:
            m = (it.get("module") or "").strip() or D.MODULE_DEFAULT
            d = mods.setdefault(m, {"urd": 0, "srs": 0, "kw": 0})
            d[kind] += 1
            if kind == "srs" and not it.get("keywords"):
                d["kw"] += 1
    print(f"{'Phân hệ':<34}{'URD':>6}{'SRS':>6}{'SRS thiếu từ khóa':>20}")
    for m, d in sorted(mods.items(), key=lambda kv: -(kv[1]["srs"] + kv[1]["urd"])):
        print(f"{m:<34}{d['urd']:>6}{d['srs']:>6}{d['kw']:>20}")
    print(
        f"\nKích thước tài liệu: URD {chars['urd']:,} ký tự, SRS {chars['srs']:,} ký tự."
    )
    big = chars["urd"] > 60_000 or chars["srs"] > 60_000 or len(srs) > 40
    if big and len(mods) > 1:
        print(
            "Khối lượng lớn: nên đối soát theo từng phân hệ - mỗi lần chạy 'candidates --module <tên>' "
            "rồi chấm các yêu cầu của phân hệ đó (xem SKILL.md, mục 'Chia theo phân hệ')."
        )
    elif big:
        print(
            "Khối lượng lớn nhưng chỉ có một phân hệ: chia theo mục lớn của tài liệu (xem SKILL.md)."
        )
    else:
        print("Khối lượng vừa phải: có thể đối soát một lượt.")


def cmd_candidates(a):
    out = Path(a.out)
    srs = load_items(out, "srs")
    idx = get_index(out)
    if srs is None or idx is None:
        raise SystemExit("Cần có srs.json và đã chạy 'ds.py graph' trước.")
    want = {x.strip() for x in a.ids.split(",")} if a.ids else None
    if a.module:
        mods_wanted = {m.strip() for m in a.module.split(",")}
        in_mod = {
            s["id"] for s in srs if (s.get("module") or "").strip() in mods_wanted
        }
        if not in_mod:
            raise SystemExit(
                f"Không có yêu cầu SRS nào thuộc phân hệ: {a.module}. Chạy 'ds.py modules' để xem tên."
            )
        want = in_mod if want is None else (want & in_mod)
    cdir = out / "candidates"
    cdir.mkdir(exist_ok=True)
    traces = load_trace(out)
    empty = []
    for s in srs:
        if want and s["id"] not in want:
            continue
        kws = list(s.get("keywords") or []) + ([s["ref"]] if s.get("ref") else [])
        t0, tr = time.perf_counter(), {}
        nodes = idx.search(kws, top=a.top, trace=tr)
        code, shown = idx.snippets(nodes) if nodes else ("", {})
        traces[s["id"]] = {
            "id": s["id"],
            "at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "keywords": kws,
            "hits": tr.get("hits", []),
            "shown": {f: [list(r) for r in rs] for f, rs in shown.items()},
            "lines": sum(y - x + 1 for rs in shown.values() for x, y in rs),
            "ms": round((time.perf_counter() - t0) * 1000, 1),
        }
        head = f"# [{s['id']}] {s.get('title', '')}\n\n{s.get('description', '')}\n\nTừ khóa: {', '.join(kws)}\n\n"
        (cdir / f"{s['id']}.md").write_text(
            head + (code or "(Không tìm thấy code ứng viên theo từ khóa.)"),
            encoding="utf-8",
        )
        if code:
            spans = "; ".join(
                f"{f}:{'+'.join(f'{x}-{y}' for x, y in rs)}" for f, rs in shown.items()
            )
            print(f"{s['id']}: {spans}")
        else:
            empty.append(s["id"])
            print(f"{s['id']}: KHÔNG CÓ ỨNG VIÊN")
    (out / "trace.jsonl").write_text(
        "".join(json.dumps(t, ensure_ascii=False) + "\n" for t in traces.values()),
        encoding="utf-8",
    )
    print(f"\nĐã ghi vào {cdir}/. Vết truy vấn: {out / 'trace.jsonl'}")
    if empty:
        print(
            f"{len(empty)} yêu cầu chưa có ứng viên ({', '.join(empty)}): tự tìm bằng Grep/Glob với từ khóa khác, "
            "hoặc sửa 'keywords' trong srs.json rồi chạy lại lệnh này với --ids."
        )


def cmd_verify(a):
    out = Path(a.out)
    issues: list[str] = []
    items = {}
    missing_module: dict[str, int] = {}

    for key, prefix in (("urd", "U"), ("srs", "S")):
        its = load_items(out, key)
        if its is None:
            continue
        md = out / f"{key}.md"
        text = D.norm(md.read_text(encoding="utf-8")) if md.exists() else None
        seen = set()
        for n, it in enumerate(its, 1):
            for fld in ("ref", "title", "description", "section", "quote"):
                it.setdefault(fld, "")
            it.setdefault("keywords", [])
            if not (it.get("module") or "").strip():
                it["module"] = D.MODULE_DEFAULT
                missing_module[key] = missing_module.get(key, 0) + 1
            it["module"] = it["module"].strip()
            if not it.get("id") or it["id"] in seen:
                new = next(
                    f"{prefix}-{k:03d}"
                    for k in range(n, n + 10_000)
                    if f"{prefix}-{k:03d}" not in seen
                )
                issues.append(
                    f"{key}.json mục {n}: id thiếu hoặc trùng ({it.get('id')!r}) -> gán {new}"
                )
                it["id"] = new
            seen.add(it["id"])
            if not it["title"] or not it["description"]:
                issues.append(f"{key}.json {it['id']}: thiếu title hoặc description")
            it["quote_ok"] = bool(
                text is not None and it["quote"] and D.norm(it["quote"]) in text
            )
            if text is not None and not it["quote_ok"]:
                issues.append(
                    f"{key}.json {it['id']}: 'quote' không có nguyên văn trong {key}.md -> sửa lại trích dẫn"
                )
        D.save_json(out / f"{key}.json", its)
        items[key] = its
        print(f"{key}.json: {len(its)} yêu cầu")

    urd, srs = items.get("urd"), items.get("srs")

    rows = load_rows(out, "urd_srs")
    if rows is not None and urd and srs:
        U, S = {u["id"] for u in urd}, {s["id"] for s in srs}
        got = {}
        for r in rows:
            uid = r.get("urd_id")
            if uid not in U:
                issues.append(f"urd_srs: mã URD không tồn tại {uid!r} -> bỏ dòng")
                continue
            if uid in got:
                issues.append(f"urd_srs: {uid} bị chấm hai lần -> giữ dòng sau")
            ids = [x for x in r.get("srs_ids", []) if x in S]
            bad = [x for x in r.get("srs_ids", []) if x not in S]
            status, note = r.get("status"), r.get("note", "")
            if bad:
                issues.append(f"urd_srs {uid}: mã SRS không tồn tại {bad} -> đã loại")
            if status not in ALL_STATUSES:
                issues.append(f"urd_srs {uid}: trạng thái không hợp lệ {status!r}")
                status = D.ST_NONE
            if status in (D.ST_OK, D.ST_PART, D.ST_CONF) and not ids:
                issues.append(
                    f"urd_srs {uid}: chấm '{status}' nhưng không có mã SRS hợp lệ -> hạ thành '{D.ST_NONE}'"
                )
                status = D.ST_NONE
            got[uid] = {"urd_id": uid, "status": status, "srs_ids": ids, "note": note}
        final = []
        for u in urd:
            if u["id"] not in got:
                issues.append(f"urd_srs: chưa chấm {u['id']}")
            final.append(
                got.get(u["id"])
                or {
                    "urd_id": u["id"],
                    "status": D.ST_NONE,
                    "srs_ids": [],
                    "note": "Chưa được đối soát",
                }
            )
        used = {x for r in final for x in r["srs_ids"]}
        extra = [s["id"] for s in srs if s["id"] not in used]
        D.save_json(out / "urd_srs.json", {"rows": final, "srs_extra": extra})
        print(
            f"urd_srs.json: {dict(Counter(r['status'] for r in final))}; {len(extra)} SRS ngoài phạm vi URD"
        )

    rows = load_rows(out, "srs_code")
    if rows is not None and srs:
        idx = get_index(out)
        src = (
            Path(D.load_json(out / "state.json")["src"])
            if (out / "state.json").exists()
            else None
        )
        S = {s["id"] for s in srs}
        got = {}
        for r in rows:
            sid = r.get("srs_id")
            if sid not in S:
                issues.append(f"srs_code: mã SRS không tồn tại {sid!r} -> bỏ dòng")
                continue
            if sid in got:
                issues.append(f"srs_code: {sid} bị chấm hai lần -> giữ dòng sau")
            ev = []
            for e in r.get("evidence", []):
                res = resolve_file(str(e.get("file", "")), idx, src)
                try:
                    a1, b1 = int(e["line_start"]), int(e["line_end"])
                except (KeyError, TypeError, ValueError):
                    a1 = b1 = 0
                if res and 1 <= a1 <= b1 <= res[1]:
                    ev.append({"file": res[0], "line_start": a1, "line_end": b1})
                else:
                    issues.append(
                        f"srs_code {sid}: dẫn chứng sai (file không tồn tại hoặc số dòng ngoài phạm vi): {e} -> đã loại"
                    )
            status, note = r.get("status"), r.get("note", "")
            if status not in ALL_STATUSES:
                issues.append(f"srs_code {sid}: trạng thái không hợp lệ {status!r}")
                status = D.ST_NONE
            if status in (D.ST_OK, D.ST_PART, D.ST_CONF) and not ev:
                issues.append(
                    f"srs_code {sid}: chấm '{status}' nhưng không có dẫn chứng code hợp lệ -> hạ thành '{D.ST_NONE}'"
                )
                status = D.ST_NONE
            got[sid] = {
                "srs_id": sid,
                "status": status,
                "evidence": ev,
                "evidence_ok": bool(ev) or status == D.ST_MISS,
                "note": note,
            }
        final = []
        for s in srs:
            if s["id"] not in got:
                issues.append(f"srs_code: chưa chấm {s['id']}")
            final.append(
                got.get(s["id"])
                or {
                    "srs_id": s["id"],
                    "status": D.ST_NONE,
                    "evidence": [],
                    "evidence_ok": False,
                    "note": "Chưa được đối soát",
                }
            )
        unmapped = D.find_unmapped(idx, final) if idx else []
        D.save_json(out / "srs_code.json", {"rows": final, "unmapped": unmapped})
        print(
            f"srs_code.json: {dict(Counter(r['status'] for r in final))}; {len(unmapped)} file có hàm chưa map"
        )

    for key, n in missing_module.items():
        print(
            f"Lưu ý: {n} mục trong {key}.json chưa có 'module' -> gán '{D.MODULE_DEFAULT}'. "
            "Nên điền tên phân hệ để báo cáo gom đúng (xem 'ds.py modules')."
        )

    pending = [
        r.get("urd_id") or r.get("srs_id")
        for k in ("urd_srs", "srs_code")
        if (out / f"{k}.json").exists()
        for r in D.load_json(out / f"{k}.json")["rows"]
        if r["status"] == D.ST_NONE
    ]
    if pending:
        print(
            f"\nCòn {len(pending)} mục '{D.ST_NONE}': {', '.join(pending)} - chấm lại (kèm dẫn chứng hợp lệ) hoặc ghi rõ lý do trong note."
        )
    if issues:
        print(f"\nCẦN XỬ LÝ ({len(issues)}):")
        for i in issues:
            print(" -", i)
        print(
            "\nSửa các file JSON tương ứng rồi chạy lại verify. Chỉ xuất báo cáo khi không còn mục nào, "
            "hoặc các mục còn lại là chủ ý (vd yêu cầu thực sự chưa chấm được)."
        )
    else:
        print("\nKhông có lỗi định dạng hay dẫn chứng. Có thể chạy report.")


def cmd_report(a):
    out = Path(a.out)
    g = lambda k: (
        D.load_json(out / f"{k}.json") if (out / f"{k}.json").exists() else None
    )
    docs, code = g("urd_srs"), g("srs_code")
    for name, d in (("urd_srs", docs), ("srs_code", code)):
        if d is not None and not isinstance(d, dict):
            raise SystemExit(
                f"{name}.json chưa được chuẩn hóa - chạy 'ds.py verify' trước."
            )
    if code and any("evidence_ok" not in r for r in code["rows"]):
        raise SystemExit(
            "srs_code.json chưa được chuẩn hóa - chạy 'ds.py verify' trước."
        )
    vcompare = (
        D.load_json(out / "version_compare.json")
        if (out / "version_compare.json").exists()
        else None
    )
    # Cột "Code nhiều version" (Có/Không) cho sheet SRS-Code: dẫn chứng có trỏ vào file thuộc họ đa phiên bản không.
    # Chi tiết các bản khác nhau thế nào xem tab "So sánh phiên bản".
    multi_version = {}
    if (out / "variants.json").exists() and code:
        multi_files = {
            v["file"]
            for f in D.load_json(out / "variants.json").get("families", [])
            for v in f["variants"]
        }
        for r in code["rows"]:
            if any(e.get("file") in multi_files for e in r.get("evidence", [])):
                multi_version[r["srs_id"]] = "Có"
    path = D.write_report(
        out,
        load_items(out, "urd"),
        load_items(out, "srs"),
        docs,
        code,
        compute_stats(out),
        vcompare,
        multi_version,
    )
    print(
        f"Đã ghi {path}"
        + (
            f"; {len(multi_version)} yêu cầu đánh dấu 'Code nhiều version' = Có"
            if multi_version
            else ""
        )
    )


def cmd_variants(a):
    import variants as VR  # noqa: E402

    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    idx = get_index(out)  # tùy chọn: đếm symbol theo graph nếu đã chạy 'graph'
    data = VR.scan(Path(a.src).resolve(), idx)
    # Cảnh báo chéo: yêu cầu đã chấm nào dính mã nhiều phiên bản (nếu đã có srs_code.json)
    warnings = None
    rows = load_rows(out, "srs_code")
    if rows:
        warnings = VR.cross_check(data, rows)
        data["srs_code_warnings"] = warnings
    D.save_json(out / "variants.json", data)
    (out / "variants.md").write_text(VR.to_md(data, warnings), encoding="utf-8")
    print(
        f"variants.json / variants.md: {len(data['families'])} họ đa phiên bản; "
        f"{len(data['canonical_files'])} bản khuyến nghị đối soát; {len(data['orphan_files'])} bản mồ côi."
    )
    for f in data["families"]:
        print(
            f"  {f['base']}: dùng bản '{f['recommended']}' ({f['recommended_file']}); "
            f"cờ: {', '.join(f['flags']) or '-'}"
        )
    if warnings:
        orphan_w = [w["id"] for w in warnings if any("MỒ CÔI" in t for t in w["tags"])]
        print(
            f"\n⚠ {len(warnings)} yêu cầu đã chấm dính mã nhiều phiên bản"
            + (
                f"; trong đó dẫn chứng là bản MỒ CÔI: {', '.join(orphan_w)}"
                if orphan_w
                else ""
            )
            + ". Xem mục CẢNH BÁO cuối variants.md."
        )


def cmd_compare(a):
    import compare_versions as CV  # noqa: E402

    out = Path(a.out)
    vp = out / "variants.json"
    if not vp.exists():
        raise SystemExit("Chưa có variants.json - chạy 'ds.py variants' trước.")
    prior = None
    if getattr(a, "resume", False) and (out / "version_compare.json").exists():
        prev = D.load_json(out / "version_compare.json")
        prior = {
            (f["base"], p["a"], p["b"]): p.get("code_issues")
            for f in prev.get("families", [])
            for p in f["pairs"]
        }
    data = CV.compare(
        D.load_json(vp),
        Path(a.src).resolve(),
        only=a.only,
        run_ocr=a.ocr,
        model=a.model,
        max_families=a.max_families,
        prior=prior,
    )
    D.save_json(out / "version_compare.json", data)
    npairs = sum(len(f["pairs"]) for f in data["families"])
    print(
        f"version_compare.json: {len(data['families'])} họ, {npairs} cặp so sánh"
        + (
            " (đã review bằng OCR+Claude CLI)"
            if a.ocr
            else " (cơ học; thêm --ocr để review bằng OCR+Claude CLI)"
        )
    )
    for f in data["families"]:
        for p in f["pairs"]:
            print(f"  {f['base']}: {p['a']}↔{p['b']} — {p['feature_summary']}")


def main():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("read")
    p.add_argument("file")
    p.add_argument("--kind", required=True, choices=["urd", "srs"])
    p.add_argument("--out", default="ket_qua")
    p.set_defaults(fn=cmd_read)
    p = sub.add_parser("graph")
    p.add_argument("--src", required=True)
    p.add_argument("--graph")
    p.add_argument("--out", default="ket_qua")
    p.set_defaults(fn=cmd_graph)
    p = sub.add_parser("candidates")
    p.add_argument("--ids")
    p.add_argument("--top", type=int, default=10)
    p.add_argument(
        "--module",
        help="chỉ các yêu cầu SRS của phân hệ này (tên như trong srs.json, có thể nhiều tên cách nhau bằng dấu phẩy)",
    )
    p.add_argument("--out", default="ket_qua")
    p.set_defaults(fn=cmd_candidates)
    p = sub.add_parser("modules")
    p.add_argument("--out", default="ket_qua")
    p.set_defaults(fn=cmd_modules)
    p = sub.add_parser("verify")
    p.add_argument("--out", default="ket_qua")
    p.set_defaults(fn=cmd_verify)
    p = sub.add_parser("stats")
    p.add_argument("--out", default="ket_qua")
    p.set_defaults(fn=cmd_stats)
    p = sub.add_parser("report")
    p.add_argument("--out", default="ket_qua")
    p.set_defaults(fn=cmd_report)
    p = sub.add_parser("variants")
    p.add_argument("--src", required=True)
    p.add_argument("--out", default="ket_qua")
    p.set_defaults(fn=cmd_variants)
    p = sub.add_parser("compare")
    p.add_argument("--src", required=True)
    p.add_argument("--out", default="ket_qua")
    p.add_argument("--only")
    p.add_argument("--ocr", action="store_true")
    p.add_argument("--model")
    p.add_argument(
        "--resume",
        action="store_true",
        help="giữ review OCR cũ còn tốt, chỉ chạy lại cặp thiếu/lỗi",
    )
    p.add_argument("--max-families", type=int, dest="max_families")
    p.set_defaults(fn=cmd_compare)
    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
