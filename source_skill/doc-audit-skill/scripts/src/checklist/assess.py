"""Chuyển câu trả lời của LLM thành CriterionResult đã kiểm chứng.

Các ràng buộc chống hallucination (code áp dụng, không tin LLM):
- Chỉ nhận kết quả cho tiêu chí có trong batch; tiêu chí không được trả lời ->
  NEEDS_REVIEW.
- PASS/FAIL phải có ít nhất một trích dẫn tìm thấy nguyên văn trong tài liệu; nếu không
  -> NEEDS_REVIEW.
- Tiêu chí cross: PASS/FAIL phải có trích dẫn đã kiểm chứng từ MỖI tài liệu trong
  `compare`.
- MISSING mà tài liệu lại có từ khoá của tiêu chí -> NEEDS_REVIEW (LLM có thể đã bỏ
  sót).
- NA chỉ hợp lệ khi tiêu chí có `na_when`.
- Vị trí bằng chứng do code xác định; severity và khuyến nghị lấy từ checklist.
"""

from __future__ import annotations

from typing import Literal

from src.checklist.evidence import FIGURE_LOCATION_TAG, MAX_QUOTE_CHARS, DocIndex
from src.checklist.models import Criterion
from src.schemas.audit import (
    FLAG_AGENT_ERROR,
    FLAG_EVIDENCE_DOC_MISSING,
    FLAG_EVIDENCE_FROM_FIGURE,
    FLAG_EVIDENCE_REQUIRED,
    FLAG_EVIDENCE_UNVERIFIED,
    FLAG_KEYWORD_FOUND,
    FLAG_NOT_ANSWERED,
    Assessment,
    CriterionResult,
    Evidence,
    EvidenceDraft,
    SourceDoc,
    Status,
)

FLAG_NA_NOT_ALLOWED = "na_not_allowed"
NOT_FOUND_LOCATION = "(không tìm thấy trong tài liệu)"
MAX_TEXT_CHARS = 700


def make_result(
    c: Criterion,
    status: Status,
    *,
    method: Literal["deterministic", "llm"],
    observed: str = "",
    reason: str = "",
    evidence: list[Evidence] | None = None,
    flags: list[str] | None = None,
) -> CriterionResult:
    return CriterionResult(
        criterion_id=c.id,
        document=c.document,
        c4_level=c.c4_level,
        area=c.area,
        title=c.title,
        severity=c.severity,
        method=method,
        status=status,
        observed=observed[:MAX_TEXT_CHARS],
        reason=reason[:MAX_TEXT_CHARS],
        evidence=evidence or [],
        recommendation=c.recommendation if status.is_defect else None,
        flags=flags or [],
        weight=c.effective_weight,
    )


def agent_failed(criteria: list[Criterion], error: str) -> list[CriterionResult]:
    return [
        make_result(
            c,
            Status.NEEDS_REVIEW,
            method="llm",
            reason=f"Agent lỗi: {error}"[:MAX_TEXT_CHARS],
            flags=[FLAG_AGENT_ERROR],
        )
        for c in criteria
    ]


def finalize(
    criteria: list[Criterion],
    assessments: list[Assessment],
    indexes: dict[str, DocIndex],
) -> tuple[list[CriterionResult], list[str]]:
    """-> (kết quả cho đúng từng tiêu chí trong `criteria`, mã tiêu chí lạ mà LLM tự
    thêm (bị bỏ))."""
    wanted = {c.id for c in criteria}
    answers: dict[str, Assessment] = {}
    dropped: list[str] = []
    for a in assessments:
        cid = a.criterion_id.strip()
        if cid not in wanted:
            dropped.append(cid)
        else:
            answers.setdefault(cid, a)  # trùng mã: giữ câu trả lời đầu tiên

    results = []
    for c in criteria:
        answer = answers.get(c.id)
        if answer is None:
            results.append(
                make_result(
                    c,
                    Status.NEEDS_REVIEW,
                    method="llm",
                    flags=[FLAG_NOT_ANSWERED],
                    reason="Agent không trả kết quả cho tiêu chí này.",
                )
            )
        else:
            results.append(_check(c, answer, indexes))
    return results, dropped


def _docs_of(c: Criterion) -> list[SourceDoc]:
    return list(c.compare) if c.document == "cross" else [c.document]


def _verify(
    draft: EvidenceDraft, c: Criterion, indexes: dict[str, DocIndex]
) -> Evidence:
    quote = draft.quote.strip()[:MAX_QUOTE_CHARS]
    candidates: list[SourceDoc] = [draft.document] if draft.document else _docs_of(c)
    for doc in candidates:
        idx = indexes.get(doc)
        if idx and (loc := idx.locate(quote)):
            return Evidence(document=doc, location=loc, quote=quote, verified=True)
    doc = (
        candidates[0]
        if candidates and candidates[0] in ("sad", "lld", "sizing")
        else _docs_of(c)[0]
    )
    return Evidence(
        document=doc, location=NOT_FOUND_LOCATION, quote=quote, verified=False
    )


def _check(
    c: Criterion, a: Assessment, indexes: dict[str, DocIndex]
) -> CriterionResult:
    status = Status(a.status)
    evidence = [_verify(d, c, indexes) for d in a.evidence if d.quote.strip()]
    verified = [e for e in evidence if e.verified]
    flags: list[str] = []
    notes: list[str] = []

    if len(verified) < len(evidence):
        flags.append(FLAG_EVIDENCE_UNVERIFIED)
    if any(FIGURE_LOCATION_TAG in e.location for e in verified):
        flags.append(FLAG_EVIDENCE_FROM_FIGURE)

    if status in (Status.PASS, Status.FAIL):
        missing_docs = [
            d for d in _docs_of(c) if d not in {e.document for e in verified}
        ]
        if not evidence:
            flags.append(FLAG_EVIDENCE_REQUIRED)
            notes.append(f"{status.value} không kèm trích dẫn.")
            status = Status.NEEDS_REVIEW
        elif not verified:
            notes.append(
                f"{status.value} nhưng không trích dẫn nào khớp nguyên văn tài liệu."
            )
            status = Status.NEEDS_REVIEW
        elif c.document == "cross" and missing_docs:
            flags.append(FLAG_EVIDENCE_DOC_MISSING)
            notes.append(
                f"{status.value} nhưng thiếu trích dẫn đã kiểm chứng từ: "
                f"{', '.join(missing_docs)}."
            )
            status = Status.NEEDS_REVIEW

    elif status == Status.MISSING:
        hits = {}
        for doc in _docs_of(c):
            if idx := indexes.get(doc):
                hits.update(
                    {f"{doc}:{k}": v for k, v in idx.keyword_hits(c.keywords).items()}
                )
        if hits:
            flags.append(FLAG_KEYWORD_FOUND)
            where = "; ".join(
                f"'{k.split(':', 1)[1]}' tại {', '.join(v)}"
                for k, v in list(hits.items())[:3]
            )
            notes.append(
                f"Agent kết luận MISSING nhưng tài liệu có từ khoá liên quan: {where}."
            )
            status = Status.NEEDS_REVIEW

    elif status == Status.NA and not c.na_when:
        flags.append(FLAG_NA_NOT_ALLOWED)
        notes.append("Tiêu chí không có điều kiện N/A.")
        status = Status.NEEDS_REVIEW

    # cắt phần của LLM trước để ghi chú kiểm chứng của code không bị cắt mất
    reason = " ".join(
        [a.reason.strip()[:300], *(f"[Kiểm chứng] {n}" for n in notes)]
    ).strip()
    return make_result(
        c,
        status,
        method="llm",
        observed=a.observed.strip(),
        reason=reason,
        evidence=evidence,
        flags=flags,
    )
