"""Tiêu chí do code kết luận (method: section_present, sizing). Chạy trước mọi LLM call,
không phụ thuộc LLM."""

from __future__ import annotations

from src.checklist.assess import make_result
from src.checklist.evidence import canon, keyword_in
from src.checklist.models import Criterion
from src.config import SizingThresholds
from src.parsers.doc_parser import DocTree, Section
from src.parsers.sizing_parser import SizingInput
from src.schemas.audit import (
    FLAG_SECTION_THIN,
    CriterionResult,
    Evidence,
    SizingResult,
    SourceDoc,
    Status,
)
from src.validators.sizing_calc import REQUIRED_INPUTS

MIN_SECTION_CHARS = 80  # section ngắn hơn ngưỡng này (kể cả con) coi như "chưa viết"

_DECLARED_KEY = {
    "peak_tps": "declared_peak_tps",
    "cpu_cores": "declared_cpu_cores",
    "storage_gb": "declared_storage_gb",
    "ram_gb": "declared_ram_gb",
}
# tham số đầu vào của từng chỉ số -> đưa vào evidence để người đọc thấy số liệu gốc
_METRIC_INPUTS = {
    "peak_tps": ("dau", "req_per_user_per_day", "peak_factor", "growth_rate_yearly"),
    "cpu_cores": ("tps_per_core",),
    "cpu_util": ("tps_per_core", "declared_cpu_cores"),
    "storage_gb": (
        "record_size_kb",
        "retention_days",
        "replication_factor",
        "write_ratio",
    ),
    "ram_gb": ("instances", "ram_per_instance_gb"),
}


# ---------------------------------------------------------------- section_present


def check_section(c: Criterion, tree: DocTree, kind: SourceDoc) -> CriterionResult:
    matched = [
        s
        for s in tree.iter_sections()
        if any(keyword_in(k, canon(s.title)) for k in c.section_keywords)
    ]
    if not matched:
        return make_result(
            c,
            Status.MISSING,
            method="deterministic",
            observed="Không có section tương ứng.",
            reason=(
                "Không tiêu đề section nào chứa từ khoá: "
                f"{', '.join(c.section_keywords)}."
            ),
        )
    best = max(matched, key=_content_len)
    ev = [
        Evidence(document=kind, location=s.path, quote=s.title, verified=True)
        for s in matched[:3]
    ]
    size = _content_len(best)
    if size < MIN_SECTION_CHARS:
        return make_result(
            c,
            Status.NEEDS_REVIEW,
            method="deterministic",
            evidence=ev,
            flags=[FLAG_SECTION_THIN],
            observed=f"Section '{best.path}' chỉ có {size} ký tự.",
            reason=f"Section có nhưng gần như trống (< {MIN_SECTION_CHARS} ký tự); "
            "cần người thẩm định xác nhận.",
        )
    return make_result(
        c,
        Status.PASS,
        method="deterministic",
        evidence=ev,
        observed=f"Có section '{best.path}' ({size} ký tự).",
        reason="Section bắt buộc có mặt.",
    )


def _content_len(s: Section) -> int:
    return len(s.text) + sum(_content_len(ch) for ch in s.children)


# ---------------------------------------------------------------- sizing


def check_sizing(
    c: Criterion, inp: SizingInput, res: SizingResult, th: SizingThresholds
) -> CriterionResult:
    m = c.sizing_metric
    if m == "inputs":
        return _inputs(c, inp, res)
    if m == "cpu_util":
        return _cpu_util(c, inp, res, th)
    if m == "overprovision":
        return _overprovision(c, inp, res, th)
    return _deviation(c, inp, res, th)


def _ev(inp: SizingInput, keys) -> list[Evidence]:
    out = []
    for k in keys:
        if p := inp.params.get(k):
            value = (
                str(int(p.value)) if float(p.value).is_integer() else f"{p.value:.10g}"
            )
            quote = f"{p.raw_name}: {value}" + (f" {p.unit}" if p.unit else "")
            out.append(
                Evidence(
                    document="sizing", location=p.location, quote=quote, verified=True
                )
            )
    return out


def _r(c, status, inp, keys, observed, reason, **kw) -> CriterionResult:
    return make_result(
        c,
        status,
        method="deterministic",
        evidence=_ev(inp, keys),
        observed=observed,
        reason=reason,
        **kw,
    )


def _inputs(c, inp, res) -> CriterionResult:
    keys = (
        *REQUIRED_INPUTS,
        "peak_factor",
        "record_size_kb",
        "retention_days",
        "replication_factor",
        "growth_rate_yearly",
        "tps_per_core",
    )
    if not res.missing_inputs:
        return _r(
            c,
            Status.PASS,
            inp,
            keys,
            "Có đủ tham số đầu vào.",
            "Đủ tham số theo yêu cầu.",
        )
    required_missing = [k for k in REQUIRED_INPUTS if k in res.missing_inputs]
    status = Status.MISSING if required_missing else Status.FAIL
    reason = (
        "Thiếu tham số bắt buộc, không tính lại được TPS/CPU/storage."
        if required_missing
        else "Thiếu một số tham số, các chỉ số phụ thuộc không tính lại được."
    )
    return _r(c, status, inp, keys, f"Thiếu: {', '.join(res.missing_inputs)}.", reason)


def _fmt(v: float | None, unit: str = "") -> str:
    return (
        "-"
        if v is None
        else f"{v:,.2f}".rstrip("0").rstrip(".") + (f" {unit}" if unit else "")
    )


def _deviation(c, inp, res, th) -> CriterionResult:
    m = c.sizing_metric
    keys = (_DECLARED_KEY[m], *_METRIC_INPUTS.get(m, ()))
    chk = res.check(m)
    if chk is None or (chk.status == "skipped" and chk.computed is None):
        note = chk.note if chk else "Thiếu tham số bắt buộc"
        return _r(
            c,
            Status.NEEDS_REVIEW,
            inp,
            keys,
            f"Không tính lại được: {note}.",
            "Thiếu tham số đầu vào để tính lại (xem SIZ-IN-01).",
        )
    if chk.declared is None:
        return _r(
            c,
            Status.MISSING,
            inp,
            keys,
            f"Không khai báo {m}; tính lại = {_fmt(chk.computed, chk.unit)}.",
            "Tài liệu không khai báo giá trị để đối chiếu.",
        )
    observed = (
        f"Khai báo {_fmt(chk.declared, chk.unit)}, tính lại "
        f"{_fmt(chk.computed, chk.unit)} "
        f"(lệch {chk.deviation:+.0%})."
    )
    if chk.status == "fail":
        return _r(
            c,
            Status.FAIL,
            inp,
            keys,
            observed,
            f"Thấp hơn giá trị tính lại quá {th.deviation_tolerance:.0%}. Công "
            f"thức: {chk.formula}",
        )
    return _r(
        c,
        Status.PASS,
        inp,
        keys,
        observed,
        f"Không thấp hơn giá trị tính lại quá {th.deviation_tolerance:.0%}. Công "
        f"thức: {chk.formula}",
    )


def _cpu_util(c, inp, res, th) -> CriterionResult:
    keys = _METRIC_INPUTS["cpu_util"]
    util = res.computed.get("cpu_util_at_peak")
    if util is None:
        return _r(
            c,
            Status.NEEDS_REVIEW,
            inp,
            keys,
            "Không tính được mức dùng CPU.",
            "Thiếu tps_per_core hoặc tổng CPU khai báo.",
        )
    observed = (
        f"CPU dự kiến dùng {util:.0%} tại cao điểm (ngưỡng {th.cpu_util_warn:.0%})."
    )
    if util > th.cpu_util_warn:
        return _r(
            c, Status.FAIL, inp, keys, observed, "Vượt ngưỡng sử dụng CPU tại cao điểm."
        )
    return _r(c, Status.PASS, inp, keys, observed, "Trong ngưỡng.")


def _overprovision(c, inp, res, th) -> CriterionResult:
    compared = [x for x in res.checks if x.deviation is not None]
    over = [x for x in compared if x.status == "warn"]
    keys = [
        _DECLARED_KEY[x.metric] for x in (over or compared) if x.metric in _DECLARED_KEY
    ]
    if not compared:
        return _r(
            c,
            Status.NEEDS_REVIEW,
            inp,
            keys,
            "Không có chỉ số nào so sánh được.",
            "Thiếu dữ liệu.",
        )
    if over:
        observed = "; ".join(f"{x.metric} lệch {x.deviation:+.0%}" for x in over)
        return _r(
            c,
            Status.FAIL,
            inp,
            keys,
            observed,
            f"Cao hơn giá trị tính lại quá {th.overprovision_tolerance:.0%}.",
        )
    return _r(
        c,
        Status.PASS,
        inp,
        keys,
        f"{len(compared)} chỉ số đều không dư quá {th.overprovision_tolerance:.0%}.",
        "Trong ngưỡng.",
    )
