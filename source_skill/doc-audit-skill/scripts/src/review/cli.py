"""Duyệt kết quả thẩm định và chốt đợt.

    # 1. Xem việc cần duyệt (NEEDS_REVIEW, lỗi critical/high, quyết định cũ)
    python -m src.review.cli todo --project ProjectX --period 2026-H1

    # 2. Ghi quyết định cho từng tiêu chí
    python -m src.review.cli decide --project ProjectX --period 2026-H1 \\
        --criterion SAD-HA-01 --action confirm --by "Nguyễn A"
    python -m src.review.cli decide --project ProjectX --period 2026-H1 \\
        --criterion SAD-HA-04 --action override \\
        --status PASS --reason "Mục 4.3 có liveness/readiness và HPA" --by "Nguyễn A" \\
        --evidence \\
      "sad|4.3 Vận hành trên Kubernetes|Mỗi service cấu hình liveness/readiness probe"

    # 3. Chốt: áp quyết định + ngoại lệ, tính verdict và điểm, ghi final_report
    #    và audit_log
    python -m src.review.cli finalize --project ProjectX --period 2026-H1 \\
        --by "Trưởng hội đồng"

Mặc định đọc kết quả agent ở runs/<kỳ>_<mã>/ (đổi bằng --run-dir).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from src.config import RUNS_DIR
from src.review.finalize import BLOCKING, FinalizeBlocked, finalize
from src.review.models import ReviewDecision, ReviewEvidence
from src.schemas.audit import AuditReport, SourceDoc, Status
from src.waivers.models import PROJECTS_DIR, ProjectStore

_SOURCE_DOCS: dict[str, SourceDoc] = {"sad": "sad", "lld": "lld", "sizing": "sizing"}


def _run_dir(a: argparse.Namespace) -> Path:
    return a.run_dir or RUNS_DIR / f"{a.period}_{a.project}"


def _report(a: argparse.Namespace) -> AuditReport:
    path = _run_dir(a) / "audit_report.json"
    if not path.exists():
        raise SystemExit(f"Không có {path}: chạy src.main cho dự án/kỳ này trước")
    return AuditReport.model_validate_json(path.read_text(encoding="utf-8"))


def _evidence(raw: str) -> ReviewEvidence:
    parts = raw.split("|", 2)
    if len(parts) < 2:
        raise SystemExit(
            f"--evidence '{raw}' phải dạng 'tài liệu|vị trí|trích dẫn' (trích dẫn "
            "có thể bỏ)"
        )
    document = _SOURCE_DOCS.get(parts[0].strip())
    if document is None:
        raise SystemExit(
            f"--evidence '{raw}': tài liệu phải là một trong {', '.join(_SOURCE_DOCS)}"
        )
    return ReviewEvidence(
        document=document,
        location=parts[1].strip(),
        quote=parts[2].strip() if len(parts) > 2 else "",
    )


def cmd_todo(store: ProjectStore, a: argparse.Namespace) -> str:
    report, rf = _report(a), store.load_review(a.period)
    decided = {d.criterion_id: d for d in rf.decisions}
    lines = []

    def row(r, note=""):
        d = decided.get(r.criterion_id)
        mark = (
            "  " if d is None else ("! " if d.agent_status != r.status.value else "✓ ")
        )
        state = (
            ""
            if d is None
            else (f" [đã {d.action}" + (f" -> {d.status}" if d.status else "") + "]")
        )
        lines.append(
            f"{mark}{r.criterion_id:<14} {r.severity.value:<8} "
            f"{r.status.value:<12} {r.title}{state}{note}"
        )

    must = [
        r
        for r in report.results
        if r.status == Status.NEEDS_REVIEW and r.severity in BLOCKING
    ]
    should = [
        r
        for r in report.results
        if r.status == Status.NEEDS_REVIEW and r.severity not in BLOCKING
    ]
    confirm = [
        r for r in report.results if r.status.is_defect and r.severity in BLOCKING
    ]
    for title, items in (
        ("Bắt buộc quyết định trước khi chốt (critical/high cần xem)", must),
        ("Nên quyết định (medium/low cần xem)", should),
        ("Nên xác nhận (lỗi critical/high do agent/code kết luận)", confirm),
    ):
        lines.append(f"\n## {title}: {len(items)}")
        for r in items:
            row(r, f" – {r.reason[:120]}" if r.status == Status.NEEDS_REVIEW else "")
    stale = [
        d.criterion_id
        for d in rf.decisions
        if (
            res := next(
                (x for x in report.results if x.criterion_id == d.criterion_id), None
            )
        )
        is None
        or res.status.value != d.agent_status
    ]
    if stale:
        lines.append(
            "\n## Quyết định cũ (agent đã chạy lại, kết quả khác) – cần duyệt "
            f"lại: {', '.join(stale)}"
        )
    lines.append("\n(✓ đã quyết định · ! quyết định cũ)")
    return "\n".join(lines).strip()


def cmd_decide(store: ProjectStore, a: argparse.Namespace) -> str:
    report = _report(a)
    r = next((x for x in report.results if x.criterion_id == a.criterion), None)
    if r is None:
        raise SystemExit(
            f"{a.criterion} không có trong kết quả của đợt này (chưa đánh giá?)"
        )
    d = ReviewDecision(
        criterion_id=r.criterion_id,
        action=a.action,
        agent_status=r.status.value,
        status=a.status,
        reason=a.reason or "",
        evidence=[_evidence(e) for e in a.evidence or []],
        reviewer=a.by,
    )
    rf = store.load_review(a.period)
    rf.upsert(d)
    store.save_review(rf)
    return f"{d.criterion_id}: {d.action}" + (
        f" {r.status.value} -> {d.status}" if d.status else ""
    )


def cmd_finalize(store: ProjectStore, a: argparse.Namespace) -> str:
    report = finalize(a.project, a.period, _run_dir(a), a.by, a.projects_dir)
    rv, score = report.review, report.score
    if rv is None or score is None:  # finalize() luôn gán review và score
        raise RuntimeError(
            f"finalize() chưa gán review/score cho {a.project} {a.period}"
        )
    sc = score.overall
    return (
        f"Đã chốt {a.project} {a.period}: {report.verdict} · điểm "
        f"{sc.score or 0:.0%} (độ phủ {sc.coverage or 0:.0%})"
        f" · sửa {len(rv.overridden)}, xác nhận {len(rv.confirmed)}, còn cần xem "
        f"{len(rv.pending)}"
        + (f" · bỏ qua quyết định cũ: {', '.join(rv.stale)}" if rv.stale else "")
        + f"\nBáo cáo: {_run_dir(a) / 'final_report.md'}\nSổ: {store.audit_log_path}"
    )


def parse_args(argv=None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Duyệt kết quả thẩm định và chốt đợt")
    p.add_argument("--projects-dir", type=Path, default=PROJECTS_DIR)
    sub = p.add_subparsers(dest="cmd", required=True)
    for name, help_ in (
        ("todo", "Việc cần duyệt"),
        ("decide", "Ghi quyết định cho một tiêu chí"),
        ("finalize", "Chốt đợt"),
    ):
        sp = sub.add_parser(name, help=help_)
        sp.add_argument("--project", required=True)
        sp.add_argument("--period", required=True)
        sp.add_argument("--run-dir", type=Path, help="Mặc định runs/<kỳ>_<mã>")
    d = sub.choices["decide"]
    d.add_argument("--criterion", required=True)
    d.add_argument("--action", choices=["confirm", "override"], required=True)
    d.add_argument(
        "--status",
        choices=["PASS", "FAIL", "MISSING", "NA"],
        help="Kết luận mới (override)",
    )
    d.add_argument("--reason", help="Bắt buộc với override")
    d.add_argument(
        "--evidence", action="append", help="'tài liệu|vị trí|trích dẫn', lặp lại được"
    )
    d.add_argument("--by", required=True)
    sub.choices["finalize"].add_argument("--by", required=True)
    return p.parse_args(argv)


def main(argv=None) -> int:
    a = parse_args(argv)
    try:
        store = ProjectStore(a.project, a.projects_dir)
        out = {"todo": cmd_todo, "decide": cmd_decide, "finalize": cmd_finalize}[a.cmd](
            store, a
        )
    except FinalizeBlocked as e:
        print(f"Chưa chốt được. {e}", file=sys.stderr)
        return 3
    except ValueError as e:  # gồm lỗi kiểm tra hợp lệ của pydantic
        print(f"Lỗi: {e}", file=sys.stderr)
        return 2
    print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
