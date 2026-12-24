"""Bước chốt đợt thẩm định sau khi người thẩm định duyệt.

    runs/<kỳ>_<mã>/audit_report.json   kết quả agent/code (không bao giờ bị ghi đè)
  + projects/<mã>/reviews/<kỳ>.yaml    quyết định của người thẩm định
  + projects/<mã>/waivers.yaml         ngoại lệ
  -> runs/<kỳ>_<mã>/final_report.{json,md}
     +  một dòng trong projects/<mã>/audit_log.jsonl

Thứ tự: áp quyết định duyệt (sửa kết luận) -> áp ngoại lệ trên kết luận cuối -> kiểm tra
còn tiêu chí critical/high NEEDS_REVIEW không (có thì không cho chốt) -> verdict, điểm
tuân thủ, ghi sổ.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from src.checklist.compliance import compute_score
from src.checklist.evidence import DocIndex
from src.checklist.models import Checklist, get_checklist
from src.parsers.doc_parser import DocTree
from src.parsers.sizing_parser import SizingInput
from src.reporters.markdown_gen import render_markdown
from src.review.models import ReviewFile
from src.schemas.audit import (
    AuditReport,
    CriterionResult,
    Evidence,
    ReviewSummary,
    Severity,
    Status,
)
from src.waivers.apply import apply_waivers, audit_log_entry
from src.waivers.models import ProjectStore

BLOCKING = (Severity.CRITICAL, Severity.HIGH)


class FinalizeBlocked(Exception):
    def __init__(self, criterion_ids: list[str]):
        self.criterion_ids = criterion_ids
        super().__init__(
            "Còn tiêu chí critical/high chưa có kết luận (NEEDS_REVIEW): "
            + ", ".join(criterion_ids)
            + (
                ". Ghi quyết định bằng `python -m src.review.cli decide ...` rồi "
                "chốt lại."
            )
        )


def load_indexes(run_dir: Path) -> dict[str, DocIndex]:
    """Dựng lại chỉ mục tài liệu từ parsed_input.json để kiểm chứng trích dẫn của người
    thẩm định."""
    path = run_dir / "parsed_input.json"
    if not path.exists():
        return {}
    parsed = json.loads(path.read_text(encoding="utf-8"))
    idx = {
        k: DocIndex.from_tree(k, DocTree.model_validate(parsed[k]))
        for k in ("sad", "lld")
        if parsed.get(k)
    }
    if parsed.get("sizing_input"):
        idx["sizing"] = DocIndex.from_sizing(
            SizingInput.model_validate(parsed["sizing_input"])
        )
    return idx


def apply_reviews(
    results: list[CriterionResult],
    rf: ReviewFile,
    indexes: dict[str, DocIndex],
    checklist: Checklist,
) -> ReviewSummary:
    by_id = {r.criterion_id: r for r in results}
    summary = ReviewSummary()
    for d in rf.decisions:
        r = by_id.get(d.criterion_id)
        if r is None or r.status.value != d.agent_status:
            summary.stale.append(
                d.criterion_id
            )  # agent đã chạy lại và ra kết quả khác: phải duyệt lại
            continue
        r.agent_status, r.review_action, r.reviewed_by, r.review_note = (
            r.status,
            d.action,
            d.reviewer,
            d.reason,
        )
        if d.action == "confirm":
            summary.confirmed.append(r.criterion_id)
            continue
        r.status = Status(d.status)
        human = []
        for e in d.evidence:
            loc = (
                indexes[e.document].locate(e.quote)
                if e.quote and e.document in indexes
                else None
            )
            human.append(
                Evidence(
                    document=e.document,
                    location=loc or e.location,
                    quote=e.quote or "(không trích dẫn – xem vị trí)",
                    verified=loc is not None,
                )
            )
        r.evidence = human + r.evidence
        c = checklist.get(r.criterion_id)
        r.recommendation = c.recommendation if (c and r.status.is_defect) else None
        summary.overridden.append(r.criterion_id)
    summary.reviewers = sorted({d.reviewer for d in rf.decisions})
    return summary


def finalize(
    project: str,
    period: str,
    run_dir: Path,
    by: str,
    projects_dir: Path,
    require_llm: bool = True,
) -> AuditReport:
    from src.agents.nodes import (
        default_summary,  # import muộn: nodes kéo theo langchain
    )

    report = AuditReport.model_validate_json(
        (run_dir / "audit_report.json").read_text(encoding="utf-8")
    )
    if (report.project_name, report.period) != (project, period):
        raise ValueError(
            f"{run_dir} là của {report.project_name} kỳ {report.period}, không "
            f"phải {project} {period}"
        )
    if require_llm and report.model is None:
        raise ValueError(
            "Đợt chốt phải chạy đủ checklist (có LLM); chạy lại src.main không có "
            "--no-llm"
        )

    store, checklist = ProjectStore(project, projects_dir), get_checklist()
    previous = store.previous_audit(period)
    for (
        r
    ) in (
        report.results
    ):  # bỏ phần xem trước lúc chạy agent, tính lại trên kết luận cuối
        r.disposition = r.waiver_id = r.previous_status = None

    review = apply_reviews(
        report.results, store.load_review(period), load_indexes(run_dir), checklist
    )
    report.follow_up = apply_waivers(
        report.results, store.load_waivers(), period, checklist, previous
    )
    review.pending = [
        r.criterion_id
        for r in report.results
        if r.status == Status.NEEDS_REVIEW and r.disposition != "na_by_decision"
    ]
    blockers = [
        r.criterion_id
        for r in report.results
        if r.criterion_id in review.pending and r.severity in BLOCKING
    ]
    if blockers:
        raise FinalizeBlocked(blockers)

    review.finalized_by, review.finalized_at = by, datetime.now()
    report.review, report.official = review, True
    report.verdict = AuditReport.compute_verdict(report.results)
    report.score = compute_score(
        report.results, checklist, report.not_assessed, (previous or {}).get("score")
    )
    report.agent_summary = report.agent_summary or report.summary
    report.summary = default_summary(report)

    (run_dir / "final_report.json").write_text(
        report.model_dump_json(indent=2), encoding="utf-8"
    )
    (run_dir / "final_report.md").write_text(render_markdown(report), encoding="utf-8")
    store.append_audit(audit_log_entry(report))
    return report
