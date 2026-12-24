"""Chuyển AuditReport (JSON) thành Markdown: bảng tổng hợp, tiêu chí không đạt,
checklist chi tiết."""

from src.schemas.audit import (
    C4_LEVELS,
    AuditReport,
    CriterionResult,
    Evidence,
    Status,
    WaiverRef,
)

DOC_LABELS = {
    "sad": "SAD – Kiến trúc giải pháp",
    "lld": "LLD – Thiết kế chi tiết",
    "sizing": "Sizing hạ tầng",
    "cross": "Nhất quán liên tài liệu",
}
C4_LABELS = {
    "context": "C1 · Context",
    "container": "C2 · Container",
    "component": "C3 · Component",
    "code": "C4 · Code",
    "deployment": "Deployment",
    "cross_cutting": "Xuyên suốt (NFR, HA/DR, bảo mật)",
}
STATUS_LABEL = {
    "PASS": "✅ Đạt",
    "FAIL": "❌ Không đạt",
    "MISSING": "⛔ Thiếu",
    "NEEDS_REVIEW": "❓ Cần xem",
    "NA": "➖ N/A",
}
SEV_ICON = {"critical": "🔴", "high": "🟠", "medium": "🟡", "low": "🔵"}
DISPOSITION_LABEL = {
    "waived": "🛡 Ngoại lệ có điều kiện",
    "na_by_decision": "🛡 N/A theo quyết định",
    "waiver_expired": "⏰ Ngoại lệ quá hạn",
    "waiver_stale": "⚠ Ngoại lệ cần xác nhận lại",
    "resolved": "✔ Đã khắc phục, đề xuất đóng ngoại lệ",
}
VERDICT_LABEL = {
    "PASS": "✅ ĐẠT",
    "PASS_WITH_CONDITIONS": "⚠️ ĐẠT CÓ ĐIỀU KIỆN",
    "FAIL": "❌ KHÔNG ĐẠT",
}
_STATUS_COLS = ("PASS", "FAIL", "MISSING", "NEEDS_REVIEW", "NA")


def render_markdown(r: AuditReport) -> str:
    out = [
        *_header(r),
        *_input_quality(r),
        *_overview(r),
        *_score(r),
        *_defects(r),
        *_follow_up(r),
        *_human_review(r),
        *_review(r),
        *_sizing(r),
        *_detail(r),
    ]
    if r.not_assessed:
        out += [
            "## Chưa đánh giá",
            "",
            "Không dùng LLM hoặc thiếu tài liệu: "
            + ", ".join(f"`{x}`" for x in r.not_assessed),
            "",
        ]
    return "\n".join(out).rstrip() + "\n"


def _cell(text: str | None) -> str:
    return (text or "").replace("|", "\\|").replace("\n", " ").strip() or "-"


def _sev(x: CriterionResult) -> str:
    return f"{SEV_ICON[x.severity.value]} {x.severity.value}"


def _evidence(evs: list[Evidence], limit: int = 2) -> str:
    if not evs:
        return "-"
    parts = []
    for e in evs[:limit]:
        mark = "✓" if e.verified else "⚠ chưa kiểm chứng"
        quote = e.quote if len(e.quote) <= 160 else e.quote[:157] + "…"
        parts.append(f"{mark} *{e.document.upper()} › {e.location}*: “{quote}”")
    if len(evs) > limit:
        parts.append(f"(+{len(evs) - limit})")
    return _cell("<br>".join(parts))


def _header(r: AuditReport) -> list[str]:
    usage = []
    if r.llm_usage:
        u = r.llm_usage
        usage = [
            (
                f"- **LLM usage:** {u.calls} call ({u.failed_calls} lỗi), "
                f"{u.input_tokens:,} input ({u.cache_read_tokens:,} từ cache) / "
                f"{u.output_tokens:,} output tokens"
            )
        ]
    return [
        f"# Báo cáo thẩm định – {r.project_name} ({r.period})",
        "",
        f"- **Run ID:** `{r.run_id}`",
        f"- **Thời gian:** {r.generated_at:%Y-%m-%d %H:%M}",
        f"- **Model:** {r.model or 'Không dùng LLM (chỉ kiểm tra bằng code)'}",
        (
            f"- **Checklist:** `{r.checklist_version or '-'}` · **Prompt:** "
            f"`{r.prompt_version or '-'}` "
            f"· **Code:** `{r.code_version or '-'}`"
        ),
        *usage,
        *(
            [
                (
                    f"- **Dùng lại kết quả:** {len(r.reused_results)} tiêu chí "
                    "(tiêu chí, prompt, model và nội dung đầu vào "
                    "không đổi so với lần chạy trước)"
                )
            ]
            if r.reused_results
            else []
        ),
        f"- **Trạng thái:** {_official(r)}"
        + (
            f" · **So với kỳ:** {r.follow_up.previous_period}"
            if r.follow_up and r.follow_up.previous_period
            else ""
        ),
        *[f"- **{k.upper()}:** `{v}`" for k, v in r.input_files.items()],
        "",
        f"## Kết luận: {VERDICT_LABEL[r.verdict]}",
        "",
        r.summary,
        "",
    ]


def _official(r: AuditReport) -> str:
    if r.official and r.review and r.review.finalized_by:
        return (
            f"ĐÃ CHỐT bởi {r.review.finalized_by} lúc "
            f"{r.review.finalized_at:%Y-%m-%d %H:%M} "
            "(đã ghi vào sổ thẩm định của dự án)"
        )
    return "Bản agent chấm, CHƯA duyệt/chốt"


def _pct(v: float | None) -> str:
    return "-" if v is None else f"{v:.0%}"


def _score(r: AuditReport) -> list[str]:
    sc = r.score
    if not sc:
        return []
    delta = ""
    if sc.previous_overall is not None and sc.overall.score is not None:
        d = sc.overall.score - sc.previous_overall
        delta = (
            f" ({'+' if d >= 0 else ''}{d:.0%} so với kỳ trước "
            f"{_pct(sc.previous_overall)})"
        )
    out = [
        "### Điểm tuân thủ có trọng số (tham khảo – KHÔNG quyết định kết luận)",
        "",
        f"**Tổng: {_pct(sc.overall.score)}**{delta} · độ phủ "
        f"{_pct(sc.overall.coverage)}",
        "",
        (
            "Điểm = trọng số tiêu chí đạt / trọng số tiêu chí đã kết luận. Độ phủ "
            "= phần đã kết luận trên toàn bộ "
            "tiêu chí áp dụng. Lỗi đang được ngoại lệ chấp nhận vẫn tính là chưa "
            "đạt; N/A không tính."
        ),
        "",
        "| Phạm vi | Điểm | Độ phủ | Trọng số đạt / đã kết luận / tổng |",
        "|---|---:|---:|---|",
    ]
    rows = [(DOC_LABELS.get(k, k), v) for k, v in sc.by_document.items()]
    rows += [
        (C4_LABELS.get(k, k), v)
        for lv in C4_LEVELS
        for k, v in sc.by_c4.items()
        if k == lv
    ]
    out += [
        f"| {label} | {_pct(v.score)} | {_pct(v.coverage)} | {v.passed_weight:g} "
        f"/ {v.decided_weight:g} / "
        f"{v.total_weight:g} |"
        for label, v in rows
    ]
    return [*out, ""]


def _human_review(r: AuditReport) -> list[str]:
    rv = r.review
    if not rv:
        return []
    out = [
        "## Duyệt của người thẩm định",
        "",
        (
            f"Người duyệt: {', '.join(rv.reviewers) or '-'} · xác nhận "
            f"{len(rv.confirmed)} "
            f"· sửa {len(rv.overridden)} · còn cần xem {len(rv.pending)}"
        ),
        "",
    ]
    items = [x for x in r.results if x.review_action == "override"]
    if items:
        out += [
            "| Mã | Tiêu chí | Agent kết luận | Kết luận cuối | Lý do | Bằng "
            "chứng của người duyệt | Người duyệt |",
            "|---|---|---|---|---|---|---|",
        ]
        out += [
            f"| `{x.criterion_id}` | {_cell(x.title)} | "
            f"{STATUS_LABEL[x.agent_status.value] if x.agent_status else '-'} "
            f"| {STATUS_LABEL[x.status.value]} | {_cell(x.review_note)} "
            f"| {_evidence(x.evidence[:1])} | {_cell(x.reviewed_by)} |"
            for x in items
        ]
        out.append("")
    if rv.stale:
        out += [
            "Quyết định bị bỏ qua vì agent đã chạy lại và ra kết quả khác: "
            f"{', '.join(rv.stale)}",
            "",
        ]
    return out


def _count_row(label: str, counts: dict[str, int]) -> str:
    return (
        f"| {label} | {sum(counts.values())} | "
        + " | ".join(str(counts[s]) for s in _STATUS_COLS)
        + " |"
    )


def _input_quality(r: AuditReport) -> list[str]:
    """Cảnh báo dữ liệu đầu vào: đặt ngay sau kết luận vì nó quyết định mức tin cậy của
    cả báo cáo."""
    if not (r.input_warnings or r.input_notes):
        return []
    out = []
    if r.input_warnings:
        out += [
            "## ⚠ Cảnh báo dữ liệu đầu vào",
            "",
            (
                "Hệ thống không đọc được đầy đủ tài liệu dưới đây. Các tiêu chí "
                "kết luận *thiếu* (MISSING) trên "
                "tài liệu đó đã được chuyển sang **cần người thẩm định xem** (cờ "
                "`input_incomplete`)."
            ),
            "",
        ]
        out += [
            f"- **{k.upper()}:** {w}" for k, ws in r.input_warnings.items() for w in ws
        ]
        out.append("")
    if r.input_notes:
        out += ["**Lưu ý về đầu vào:**", ""]
        out += [
            f"- **{k.upper()}:** {n}" for k, ns in r.input_notes.items() for n in ns
        ]
        out.append("")
    return out


def _overview(r: AuditReport) -> list[str]:
    head = [
        "| | Tổng | " + " | ".join(STATUS_LABEL[s] for s in _STATUS_COLS) + " |",
        "|---|---:|" + "---:|" * len(_STATUS_COLS),
    ]
    docs = [d for d in DOC_LABELS if any(x.document == d for x in r.results)]
    levels = [lv for lv in C4_LEVELS if any(x.c4_level == lv for x in r.results)]
    sev = r.count_defects_by_severity()
    return [
        "## Tổng hợp",
        "",
        "### Theo tài liệu",
        "",
        *head,
        *[_count_row(DOC_LABELS[d], r.count_by_status(document=d)) for d in docs],
        _count_row("**Tổng**", r.count_by_status()),
        "",
        "### Theo mức C4",
        "",
        *head,
        *[_count_row(C4_LABELS[lv], r.count_by_status(c4_level=lv)) for lv in levels],
        "",
        "### Tiêu chí không đạt theo mức độ (lỗi còn hiệu lực)",
        "",
        "| Mức độ | Số tiêu chí |",
        "|---|---:|",
        *[f"| {SEV_ICON[k]} {k} | {v} |" for k, v in sev.items()],
        *(
            [
                "| 🛡 đang được ngoại lệ chấp nhận (không tính ở trên) | "
                f"{len(r.waived())} |"
            ]
            if r.waived()
            else []
        ),
        "",
    ]


def _defects(r: AuditReport) -> list[str]:
    items = r.defects()
    if not items:
        return []
    out = [
        "## Tiêu chí không đạt",
        "",
        "Không gồm lỗi đang được ngoại lệ còn hạn chấp nhận (xem mục Ngoại lệ).",
        "",
        "| Mã | Mức độ | Kết quả | Tiêu chí | Hiện trạng | Bằng chứng | Khuyến nghị |",
        "|---|---|---|---|---|---|---|",
    ]
    out += [
        f"| `{x.criterion_id}` | {_sev(x)} | {STATUS_LABEL[x.status.value]} | "
        f"{_cell(x.title)} "
        f"| {_cell(x.observed)} | {_evidence(x.evidence)} | {_cell(x.recommendation)} |"
        for x in items
    ]
    return [*out, ""]


def _waiver_rows(items: list[WaiverRef], with_conditions: bool = True) -> list[str]:
    head = (
        "| Ngoại lệ | Tiêu chí | Mức độ | Kết quả kỳ này | Lý do | Điều kiện | "
        "Hạn | Gia hạn | Duyệt |"
    )
    rows = [head, "|---|---|---|---|---|---|---|---:|---|"]
    rows += [
        f"| `{w.waiver_id}` | `{w.criterion_id}` {_cell(w.title)} | "
        f"{SEV_ICON[w.severity.value] + ' ' + w.severity.value if w.severity else '-'} "
        "| "
        f"{STATUS_LABEL.get(w.result_status, w.result_status)} | {_cell(w.reason)} | "
        f"{_cell('; '.join(w.conditions)) if with_conditions else '-'} | "
        f"{w.expires or '-'} | {w.extensions} | "
        f"{_cell(w.approved_by)} ({w.approved_in}) |"
        for w in items
    ]
    return rows


def _follow_up(r: AuditReport) -> list[str]:
    fu = r.follow_up
    if not fu or not (fu.waivers or fu.regressions or fu.fixed):
        return []
    out = ["## Ngoại lệ và theo dõi giữa các kỳ", ""]
    sections = [
        (
            "### 🛡 Điều kiện đang theo dõi (lỗi được chấp nhận có điều kiện)",
            ("waived",),
            "Không chặn phê duyệt khi còn hạn; kết luận tối đa là ĐẠT CÓ ĐIỀU KIỆN.",
        ),
        (
            "### ⏰ Ngoại lệ quá hạn – tính lỗi trở lại",
            ("waiver_expired",),
            "Cam kết không được thực hiện đúng hạn. Gia hạn hoặc khắc phục.",
        ),
        (
            "### ⚠ Ngoại lệ cần hội đồng xác nhận lại",
            ("waiver_stale",),
            "Tiêu chí đã đổi nội dung sau khi duyệt ngoại lệ; lỗi được tính cho "
            "tới khi xác nhận lại (CLI reconfirm).",
        ),
        (
            "### ✔ Đã khắc phục – đề xuất đóng ngoại lệ",
            ("resolved",),
            "Kỳ này tiêu chí đạt. Người thẩm định kiểm tra rồi đóng bằng CLI close.",
        ),
        (
            "### 🛡 Tiêu chí không áp dụng theo quyết định của hội đồng",
            ("na_by_decision",),
            "",
        ),
    ]
    for title, dispositions, note in sections:
        items = fu.by_disposition(*dispositions)
        if items:
            out += [title, "", *([note, ""] if note else []), *_waiver_rows(items), ""]
    other = [w for w in fu.waivers if w.disposition is None]
    if other:
        out += [
            "### Ngoại lệ khác (tiêu chí chưa đánh giá, cần xem, hoặc N/A)",
            "",
            *_waiver_rows(other),
            "",
        ]
    if fu.regressions:
        out += [
            f"### ↘ Hồi quy so với kỳ {fu.previous_period} (đã đạt, nay không đạt)",
            "",
            ", ".join(f"`{x}`" for x in fu.regressions),
            "",
        ]
    if fu.fixed:
        out += [
            f"### ↗ Đã khắc phục so với kỳ {fu.previous_period}",
            "",
            ", ".join(f"`{x}`" for x in fu.fixed),
            "",
        ]
    return out


def _review(r: AuditReport) -> list[str]:
    items = [
        x
        for x in r.results
        if x.status == Status.NEEDS_REVIEW and x.disposition != "na_by_decision"
    ]
    if not items:
        return []
    out = [
        "## Cần người thẩm định xem",
        "",
        "Agent không đủ căn cứ, hoặc code không kiểm chứng được kết luận của agent.",
        "",
        "| Mã | Mức độ | Tiêu chí | Lý do | Cờ |",
        "|---|---|---|---|---|",
    ]
    out += [
        f"| `{x.criterion_id}` | {_sev(x)} | {_cell(x.title)} | {_cell(x.reason)} "
        f"| {_cell(', '.join(x.flags))} |"
        for x in items
    ]
    return [*out, ""]


def _num(v: float | None, fmt: str = "g") -> str:
    return "-" if v is None else format(v, fmt)


def _sizing(r: AuditReport) -> list[str]:
    if not (r.sizing and r.sizing.checks):
        return []
    out = [
        "## Kết quả tính lại sizing",
        "",
        "| Chỉ số | Khai báo | Tính lại | Lệch | Trạng thái | Công thức |",
        "|---|---:|---:|---:|---|---|",
    ]
    out += [
        f"| {c.metric} ({c.unit}) | {_num(c.declared)} | {_num(c.computed)} | "
        f"{_num(c.deviation, '+.0%')} "
        f"| {c.status} | `{c.formula or c.note}` |"
        for c in r.sizing.checks
    ]
    return [*out, ""]


def _detail(r: AuditReport) -> list[str]:
    out = ["## Checklist chi tiết"]
    for doc, label in DOC_LABELS.items():
        items = [x for x in r.results if x.document == doc]
        if not items:
            continue
        out += [
            "",
            f"### {label} ({len(items)})",
            "",
            "| Mã | C4 | Tiêu chí | Kết quả | Mức độ | Hiện trạng / Lý do | Bằng "
            "chứng |",
            "|---|---|---|---|---|---|---|",
        ]
        out += [
            f"| `{x.criterion_id}` | {C4_LABELS[x.c4_level].split(' · ')[0]} | "
            f"{_cell(x.title)} "
            f"| {_status_cell(x)} | {_sev(x)} | {_cell(_obs_reason(x))} "
            f"| {_evidence(x.evidence)} |"
            for x in items
        ]
    return [*out, ""]


def _status_cell(x: CriterionResult) -> str:
    label = STATUS_LABEL[x.status.value]
    if x.review_action == "override" and x.agent_status:
        label += f"<br>👤 sửa từ {STATUS_LABEL[x.agent_status.value]}"
    elif x.review_action == "confirm":
        label += "<br>👤 đã xác nhận"
    if x.disposition:
        label += f"<br>{DISPOSITION_LABEL[x.disposition]} `{x.waiver_id}`"
    if x.previous_status and x.previous_status != x.status.value:
        label += (
            f"<br>(kỳ trước: {STATUS_LABEL.get(x.previous_status, x.previous_status)})"
        )
    return label


def _obs_reason(x: CriterionResult) -> str:
    if x.observed and x.reason:
        return f"{x.observed} — {x.reason}"
    return x.observed or x.reason
