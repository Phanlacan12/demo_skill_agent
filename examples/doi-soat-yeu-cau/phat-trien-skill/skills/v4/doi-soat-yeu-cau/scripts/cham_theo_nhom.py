"""Chấm SRS ↔ code theo NHÓM yêu cầu: một lời gọi AI cho nhiều yêu cầu cùng phân hệ.

`doisoat.match_code` của skill gọi AI riêng cho từng yêu cầu (rồi gọi thêm một lần kiểm
tra ngược cho ca Khớp / Khớp một phần): với SRS cả hệ thống là hàng nghìn lời gọi. Ở đây
các yêu cầu cùng phân hệ được gom thành nhóm (`size` yêu cầu), dùng chung code ứng viên:

    pass 1   một lời gọi chấm cả nhóm (cùng hướng dẫn, ví dụ mâu thuẫn của match_code)
    pass 2   một lời gọi kiểm tra ngược cho các ca Khớp / Khớp một phần của nhóm

Giữ nguyên các luật kiểm của match_code cho TỪNG yêu cầu: dẫn chứng phải nằm trong đoạn
code đã đưa cho AI; có mâu thuẫn critical mà vẫn Khớp / Khớp một phần -> Mâu thuẫn; không
có dẫn chứng hợp lệ -> Chưa chấm; không có code ứng viên -> Thiếu (không gọi AI).
"""

from __future__ import annotations

import copy
from collections import Counter
from typing import Any, Callable

CODE_BUDGET = 40_000  # ký tự code ứng viên mỗi nhóm (match_code: 24.000 mỗi yêu cầu)
NODES_PER_REQ = 8  # symbol ứng viên tốt nhất của mỗi yêu cầu đưa vào nhóm


def groups(reqs: list[dict[str, Any]], size: int) -> list[list[dict[str, Any]]]:
    """Nhóm yêu cầu theo phân hệ (giữ thứ tự), mỗi nhóm tối đa `size` yêu cầu."""
    by_mod: dict[str, list[dict[str, Any]]] = {}
    for r in reqs:
        by_mod.setdefault(str(r.get("module") or ""), []).append(r)
    out = []
    for items in by_mod.values():
        out += [items[i : i + size] for i in range(0, len(items), size)]
    return out


def schemas(ds: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    """Schema trả lời của pass 1 và pass 2: mảng `results`, mỗi phần tử có srs_id."""
    one = copy.deepcopy(ds.CODE_SCHEMA)
    one["properties"] = {"srs_id": {"type": "string"}, **one["properties"]}
    one["required"] = ["srs_id", *one["required"]]
    adv = copy.deepcopy(ds.ADVERSARIAL_SCHEMA)
    adv["properties"] = {"srs_id": {"type": "string"}, **adv["properties"]}
    adv["required"] = ["srs_id", *adv["required"]]
    wrap = lambda item: {  # noqa: E731
        "type": "object",
        "properties": {"results": {"type": "array", "items": item}},
        "required": ["results"],
    }
    return wrap(one), wrap(adv)


def keywords(req: dict[str, Any]) -> list[str]:
    """Từ khoá tìm code của yêu cầu (như match_code)."""
    return list(req.get("keywords") or []) + ([req["ref"]] if req.get("ref") else [])


def no_candidate(ds: Any, req: dict[str, Any]) -> dict[str, Any]:
    """Không tìm thấy code ứng viên: Thiếu, không gọi AI (ghi chú như match_code)."""
    return {
        "srs_id": req["id"],
        "status": ds.ST_MISS,
        "evidence": [],
        "evidence_ok": False,
        "note": "Không tìm thấy code ứng viên theo từ khóa: "
        + ", ".join(keywords(req))
        + ". Có thể chưa hiện thực, hoặc từ khóa chưa đúng - cần rà tay.",
    }


def req_block(reqs: list[dict[str, Any]]) -> str:
    """Danh sách yêu cầu trong prompt."""
    return "\n".join(
        f"[{r['id']}] {r.get('title', '')}: {r.get('description', '')}" for r in reqs
    )


def judge_group(
    ds: Any,
    llm: Any,
    reqs: list[dict[str, Any]],
    idx: Any,
    glossary: str = "",
    check: Callable[[], None] = lambda: None,
) -> list[dict[str, Any]]:
    """Chấm một nhóm yêu cầu; trả các dòng srs_code theo đúng thứ tự `reqs`."""
    rows: dict[str, dict[str, Any]] = {}
    nodes: list[dict[str, Any]] = []
    seen: set[str] = set()
    ask: list[dict[str, Any]] = []
    for r in reqs:
        found = idx.search(keywords(r))
        if not found:
            rows[r["id"]] = no_candidate(ds, r)
            continue
        ask.append(r)
        for n in found[:NODES_PER_REQ]:
            if n["id"] not in seen:
                seen.add(n["id"])
                nodes.append(n)
    if ask:
        code, shown = idx.snippets(nodes, budget=CODE_BUDGET)
        check()
        rows.update(_pass1(ds, llm, ask, code, shown, glossary))
        again = [
            r
            for r in ask
            if rows[r["id"]]["status"] in (ds.ST_OK, ds.ST_PART)
            and rows[r["id"]]["evidence"]
        ]
        if again:
            check()
            _pass2(ds, llm, again, rows, code)
    return [rows[r["id"]] for r in reqs]


def _pass1(
    ds: Any, llm: Any, reqs: list[dict[str, Any]], code: str, shown: dict, glossary: str
) -> dict[str, dict[str, Any]]:
    """Một lời gọi chấm cả nhóm, rồi kiểm từng kết quả như match_code."""
    schema, _ = schemas(ds)
    prompt = (
        "Kiểm tra mã nguồn dưới đây có hiện thực ĐÚNG TỪNG yêu cầu SRS trong danh sách không. "
        "Trả về đúng MỘT kết quả cho MỖI mã yêu cầu (trường srs_id), không bỏ sót.\n\n"
        "QUAN TRỌNG — Quy trình đánh giá bắt buộc cho từng yêu cầu:\n"
        "1. Đọc kỹ TỪNG chi tiết của yêu cầu: điều kiện, ngưỡng số, tên nút/thông báo, luồng xử lý, phương thức tương tác.\n"
        "2. Với MỖI chi tiết, tìm đoạn code tương ứng và SO SÁNH giá trị/hành vi cụ thể.\n"
        "3. Liệt kê TẤT CẢ điểm code làm khác SRS vào trường 'contradictions' của yêu cầu đó — DÙ NHỎ.\n"
        "4. Chỉ chấm 'Khớp' khi contradictions RỖNG và MỌI chi tiết SRS đều có code đúng.\n\n"
        f"Trạng thái:\n"
        f"- {ds.ST_OK}: code hiện thực đầy đủ, đúng quy tắc, KHÔNG có mâu thuẫn nào.\n"
        f"- {ds.ST_PART}: có hiện thực nhưng thiếu điều kiện/nhánh/trường dữ liệu.\n"
        f"- {ds.ST_MISS}: các đoạn code không hiện thực yêu cầu này.\n"
        f"- {ds.ST_CONF}: code làm KHÁC với yêu cầu — có ít nhất 1 contradiction với severity=critical.\n"
        f"  Lưu ý: có code liên quan KHÔNG có nghĩa là Khớp. Nếu code có nhưng logic/giá trị/luồng SAI → {ds.ST_CONF}.\n"
        "Dẫn chứng (evidence) lấy đúng đường dẫn và số dòng đã hiển thị, chỉ của đoạn code liên quan tới yêu cầu đó.\n\n"
        + ds.FEW_SHOT_CONTRADICTIONS
        + (f"\nBảng thuật ngữ của dự án:\n{glossary}\n" if glossary else "")
        + f"\n<yeu_cau>\n{req_block(reqs)}\n</yeu_cau>\n\n<ma_nguon>\n{code}\n</ma_nguon>"
    )
    got = {
        str(r.get("srs_id")): r
        for r in llm.call(prompt, "ghi_ket_qua_kiem_tra_code_nhom", schema).get(
            "results", []
        )
    }
    out = {}
    for req in reqs:
        r = got.get(req["id"])
        if r is None:
            out[req["id"]] = {
                "srs_id": req["id"],
                "status": ds.ST_NONE,
                "evidence": [],
                "evidence_ok": False,
                "note": "AI không trả kết luận cho yêu cầu này trong nhóm; cần người đối soát.",
                "agent_error": True,
            }
            continue
        contradictions = r.get("contradictions") or []
        ev = [
            e
            for e in r.get("evidence") or []
            if any(
                a <= e["line_start"] <= e["line_end"] <= b
                for a, b in shown.get(e["file"], [])
            )
        ]
        status = r.get("status") or ds.ST_NONE
        note = str(r.get("note") or "") + (
            ""
            if len(ev) == len(r.get("evidence") or [])
            else " [Đã loại dẫn chứng sai vị trí]"
        )
        critical = [c for c in contradictions if c.get("severity") == "critical"]
        if critical and status in (ds.ST_OK, ds.ST_PART):
            status = ds.ST_CONF
            note += f" [Tự nâng lên Mâu thuẫn: {len(critical)} điểm critical]"
        ok = bool(ev) or status == ds.ST_MISS
        if not ok:
            note += f" [Model chấm '{status}' nhưng không có dẫn chứng code hợp lệ]"
            status = ds.ST_NONE
        row = {
            "srs_id": req["id"],
            "status": status,
            "evidence": ev,
            "evidence_ok": ok,
            "note": note,
        }
        if contradictions:
            row["contradictions"] = contradictions
        out[req["id"]] = row
    return out


def _pass2(
    ds: Any,
    llm: Any,
    reqs: list[dict[str, Any]],
    rows: dict[str, dict[str, Any]],
    code: str,
) -> None:
    """Một lời gọi kiểm tra ngược các ca Khớp / Khớp một phần của nhóm (như
    adversarial_verify của match_code); nâng lên Mâu thuẫn khi tìm thấy mâu thuẫn."""
    _, schema = schemas(ds)
    listed = "\n".join(
        f"[{r['id']}] (đã chấm: {rows[r['id']]['status']}) {r.get('title', '')}: {r.get('description', '')}"
        for r in reqs
    )
    prompt = (
        "Bạn là adversarial reviewer. Nhiệm vụ: TÌM MÂU THUẪN giữa từng yêu cầu SRS dưới đây và code.\n\n"
        "Một reviewer trước đó đã chấm các yêu cầu này (ghi trong ngoặc). Bạn KHÔNG tin kết quả đó. "
        "Hãy đọc lại từ đầu và cố tìm điểm code làm SAI so với SRS, cho TỪNG yêu cầu (trường srs_id).\n\n"
        "Tập trung vào:\n"
        "- Giá trị cụ thể: ngưỡng số, tên nút, nội dung thông báo, mã lỗi\n"
        "- Luồng xử lý: thứ tự bước, điều kiện rẽ nhánh, phân quyền\n"
        "- Phương thức tương tác: chuột phải vs nút, popup vs inline, chỉ xem vs chỉnh sửa\n"
        "- Code bị vô hiệu hóa: comment out, biến flag tắt, hàm trống\n\n"
        "Nếu tìm thấy ít nhất 1 mâu thuẫn nghiêm trọng → revised_status = 'Mâu thuẫn'. "
        "Nếu không tìm thấy gì → giữ nguyên status cũ.\n\n"
        + ds.FEW_SHOT_CONTRADICTIONS
        + f"\n<yeu_cau>\n{listed}\n</yeu_cau>\n\n<ma_nguon>\n{code}\n</ma_nguon>"
    )
    for r in llm.call(prompt, "adversarial_verify_nhom", schema).get("results", []):
        row = rows.get(str(r.get("srs_id")))
        found = r.get("contradictions_found") or []
        if (
            row is None
            or not found
            or r.get("revised_status") != ds.ST_CONF
            or row["status"] == ds.ST_CONF
        ):
            continue
        details = "; ".join(
            f"SRS: {c['srs_says']} → Code: {c['code_does']}" for c in found
        )
        row["status"] = ds.ST_CONF
        row["note"] += f" [Adversarial review phát hiện mâu thuẫn: {details}]"
        row["contradictions"] = row.get("contradictions", []) + [
            {
                "srs_detail": c["srs_says"],
                "code_behavior": c["code_does"],
                "severity": "critical",
            }
            for c in found
        ]


def summary(rows: list[dict[str, Any]]) -> dict[str, int]:
    """Đếm trạng thái (cho log)."""
    return dict(Counter(r["status"] for r in rows))
