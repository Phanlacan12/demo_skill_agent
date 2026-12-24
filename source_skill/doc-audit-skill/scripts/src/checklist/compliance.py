"""Điểm tuân thủ có trọng số. Chỉ để theo dõi xu hướng giữa các kỳ và so sánh dự án,
KHÔNG quyết định verdict: điểm cộng dồn có thể che một lỗi critical (92% nhưng không có
RTO/RPO vẫn không thể phê duyệt).

- score    = trọng số PASS / trọng số tiêu chí đã kết luận (PASS, FAIL, MISSING)
- coverage = trọng số đã kết luận / trọng số mọi tiêu chí áp dụng được (gồm NEEDS_REVIEW
  và chưa đánh giá)
- Không tính: NA, N/A theo quyết định của hội đồng.
- Lỗi đang được ngoại lệ chấp nhận có điều kiện VẪN tính là chưa đạt: điểm phản ánh mức
  tuân thủ thực tế.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Literal

from src.checklist.models import Checklist
from src.schemas.audit import ComplianceScore, CriterionResult, ScoreItem, Status


def _item(rows: Iterable[tuple[float, str]]) -> ScoreItem:
    """rows: (trọng số, 'pass' | 'decided' | 'open')."""
    it = ScoreItem()
    for w, kind in rows:
        it.total_weight += w
        if kind in ("pass", "decided"):
            it.decided_weight += w
        if kind == "pass":
            it.passed_weight += w
    if it.decided_weight:
        it.score = round(it.passed_weight / it.decided_weight, 4)
    if it.total_weight:
        it.coverage = round(it.decided_weight / it.total_weight, 4)
    it.passed_weight, it.decided_weight, it.total_weight = (
        round(x, 2) for x in (it.passed_weight, it.decided_weight, it.total_weight)
    )
    return it


def _kind(r: CriterionResult) -> str | None:
    if r.status == Status.NA or r.disposition == "na_by_decision":
        return None  # không áp dụng
    if r.status == Status.PASS:
        return "pass"
    return "decided" if r.status.is_defect else "open"


def compute_score(
    results: list[CriterionResult],
    checklist: Checklist,
    not_assessed: list[str],
    previous_overall: float | None = None,
) -> ComplianceScore:
    rows: list[tuple[str, str, float, str]] = []  # (document, c4_level, weight, kind)
    for r in results:
        if (k := _kind(r)) is not None:
            rows.append((r.document, r.c4_level, r.weight, k))
    for cid in not_assessed:
        if c := checklist.get(cid):
            rows.append((c.document, c.c4_level, c.effective_weight, "open"))

    def group(idx: Literal[0, 1]) -> dict[str, ScoreItem]:
        keys = dict.fromkeys(row[idx] for row in rows)
        return {
            k: _item((w, kind) for *g, w, kind in rows if g[idx] == k) for k in keys
        }

    return ComplianceScore(
        overall=_item((w, kind) for _, _, w, kind in rows),
        by_document=group(0),
        by_c4=group(1),
        previous_overall=previous_overall,
    )
