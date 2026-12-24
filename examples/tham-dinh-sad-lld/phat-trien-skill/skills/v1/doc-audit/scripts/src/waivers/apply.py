"""Áp ngoại lệ của dự án lên kết quả checklist và so với kỳ thẩm định chính thức trước.

Chạy SAU khi agent và code đã chấm (bước aggregate). Không đổi `status` gốc, chỉ gán `disposition`:

| Ngoại lệ (active)                 | Kết quả kỳ này | disposition      | Ảnh hưởng verdict                    |
|-----------------------------------|----------------|------------------|--------------------------------------|
| conditional_pass, còn hạn         | FAIL/MISSING   | waived           | Không chặn; verdict tối đa PWC       |
| not_applicable                    | FAIL/MISSING/NEEDS_REVIEW | na_by_decision | Không tính lỗi / không cần xem |
| bất kỳ, đã quá `expires`          | FAIL/MISSING   | waiver_expired   | Tính lỗi bình thường                 |
| bất kỳ, tiêu chí đổi nội dung     | FAIL/MISSING   | waiver_stale     | Tính lỗi; hội đồng xác nhận lại      |
| conditional_pass                  | PASS           | resolved         | Đề xuất đóng (người đóng bằng CLI)   |
| bất kỳ                            | NEEDS_REVIEW   | (không)          | Giữ NEEDS_REVIEW, hiện kèm ngoại lệ  |
"""

from __future__ import annotations

from src.checklist.models import Checklist
from src.schemas.audit import (
    CriterionResult,
    Disposition,
    FollowUp,
    Status,
    WaiverRef,
)
from src.waivers.models import Waiver, WaiverFile, period_key


def _disposition(
    w: Waiver, r: CriterionResult, stale: bool, expired: bool
) -> Disposition | None:
    if r.status == Status.PASS:
        return "resolved" if w.type == "conditional_pass" else None
    if r.status == Status.NA:
        return None
    if stale:
        return "waiver_stale" if r.status.is_defect else None
    if expired:
        return "waiver_expired" if r.status.is_defect else None
    if w.type == "not_applicable":
        return "na_by_decision"
    return "waived" if r.status.is_defect else None


def apply_waivers(
    results: list[CriterionResult],
    waivers: WaiverFile,
    period: str,
    checklist: Checklist,
    previous: dict | None = None,
) -> FollowUp:
    by_id = {r.criterion_id: r for r in results}
    prev_status: dict[str, str] = (previous or {}).get("statuses", {})
    follow = FollowUp(previous_period=(previous or {}).get("period"))

    for r in results:
        r.previous_status = prev_status.get(r.criterion_id)
        if r.previous_status == "PASS" and r.status.is_defect:
            follow.regressions.append(r.criterion_id)
        elif r.previous_status in ("FAIL", "MISSING") and r.status == Status.PASS:
            follow.fixed.append(r.criterion_id)

    for w in waivers.waivers:
        if w.status != "active" or period_key(w.approved_in) > period_key(period):
            continue  # đã đóng/thu hồi, hoặc duyệt cho kỳ sau (chạy lại kỳ cũ không bị ảnh hưởng)
        c = checklist.get(w.criterion_id)
        res = by_id.get(w.criterion_id)
        disposition = None
        if res is not None:
            disposition = _disposition(
                w,
                res,
                stale=c is None or c.content_hash != w.current_hash,
                expired=w.expired_at(period),
            )
            res.waiver_id = w.id
            res.disposition = disposition
        follow.waivers.append(
            WaiverRef(
                waiver_id=w.id,
                criterion_id=w.criterion_id,
                type=w.type,
                title=c.title if c else "(tiêu chí không còn trong checklist)",
                severity=c.severity if c else None,
                result_status=res.status.value if res else "NOT_ASSESSED",
                disposition=(
                    disposition if res else ("waiver_stale" if c is None else None)
                ),
                reason=w.reason,
                conditions=w.conditions,
                approved_by=w.approved_by,
                approved_in=w.approved_in,
                expires=w.expires,
                extensions=w.extensions,
            )
        )
    return follow


def audit_log_entry(report) -> dict:
    """Một dòng audit_log.jsonl: đủ để kỳ sau so sánh, không chứa nội dung tài liệu."""
    review, score = report.review, report.score
    return {
        "period": report.period,
        "run_id": report.run_id,
        "generated_at": report.generated_at.isoformat(timespec="seconds"),
        "finalized_at": (
            review.finalized_at.isoformat(timespec="seconds")
            if review and review.finalized_at
            else None
        ),
        "finalized_by": review.finalized_by if review else None,
        "verdict": report.verdict,
        "score": score.overall.score if score else None,
        "coverage": score.overall.coverage if score else None,
        "model": report.model,
        "checklist_version": report.checklist_version,
        "prompt_version": report.prompt_version,
        "code_version": report.code_version,
        "input_files": report.input_files,
        "statuses": {r.criterion_id: r.status.value for r in report.results},
        # kết luận của agent ở các tiêu chí bị người thẩm định sửa -> đo tỷ lệ sửa theo tiêu chí
        "overrides": {
            r.criterion_id: {
                "agent": r.agent_status.value,
                "final": r.status.value,
                "by": r.reviewed_by,
            }
            for r in report.results
            if r.review_action == "override" and r.agent_status
        },
        "reviewers": review.reviewers if review else [],
        "dispositions": {
            r.criterion_id: r.disposition for r in report.results if r.disposition
        },
        "waivers_applied": sorted(
            {r.waiver_id for r in report.results if r.disposition and r.waiver_id}
        ),
        "not_assessed": report.not_assessed,
    }
