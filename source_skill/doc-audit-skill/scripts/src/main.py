"""Entrypoint CLI.

Ví dụ:
    python -m src.main --project ProjectX \\
        --sad samples/sample_project_01/sad.docx \\
        --lld samples/sample_project_01/lld.docx \\
        --sizing samples/sample_project_01/sizing.xlsx

    # chỉ chạy lớp deterministic (không cần API key)
    python -m src.main --project ProjectX --sad ... --no-llm
"""

import argparse
import json
import logging
import shutil
import sys
from datetime import date
from pathlib import Path

from src.config import RUNS_DIR, get_settings
from src.parsers.doc_parser import parse_document
from src.parsers.sizing_parser import parse_sizing
from src.reporters.markdown_gen import render_markdown
from src.schemas.audit import AuditReport
from src.waivers.models import PROJECTS_DIR, ProjectStore, period_key

log = logging.getLogger("doc_audit")


def current_period(d: date | None = None) -> str:
    d = d or date.today()
    return f"{d.year}-H{1 if d.month <= 6 else 2}"


def parse_args(argv=None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Thẩm định SAD / LLD / Sizing")
    p.add_argument(
        "--project",
        required=True,
        help=(
            "Mã dự án: tên thư mục run và thư mục projects/<mã>/ chứa ngoại lệ, "
            "sổ thẩm định"
        ),
    )
    p.add_argument("--sad", type=Path, help=".docx / .pdf / .md")
    p.add_argument("--lld", type=Path, help=".docx / .pdf / .md")
    p.add_argument("--sizing", type=Path, help=".xlsx / .docx")
    p.add_argument(
        "--period", default=current_period(), help="Kỳ thẩm định, VD: 2026-H1"
    )
    p.add_argument(
        "--out", type=Path, default=RUNS_DIR, help="Thư mục gốc chứa các run"
    )
    p.add_argument(
        "--no-llm", action="store_true", help="Chỉ chạy kiểm tra deterministic"
    )
    p.add_argument(
        "--no-cache",
        action="store_true",
        help=(
            "Không dùng lại câu trả lời LLM đã lưu (vẫn dùng cache đọc lướt tài "
            "liệu dài)"
        ),
    )
    p.add_argument(
        "--projects-dir",
        type=Path,
        default=PROJECTS_DIR,
        help="Thư mục chứa dữ liệu theo dự án",
    )
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args(argv)
    if not (args.sad or args.lld or args.sizing):
        p.error("Cần ít nhất một trong --sad / --lld / --sizing")
    for f in (args.sad, args.lld, args.sizing):
        if f and not f.exists():
            p.error(f"Không tìm thấy file: {f}")
    try:
        period_key(args.period)
        ProjectStore(args.project, args.projects_dir)
    except ValueError as e:
        p.error(str(e))
    return args


def run(args: argparse.Namespace, track: bool = True) -> AuditReport:
    """Chạy một lần thẩm định. track=False: không mở MLflow run (dùng khi eval tự quản
    lý MLflow)."""
    from src.agents.graph import (
        build_graph,  # import muộn: --help không cần load langgraph
    )
    from src.agents.versioning import prompt_manifest

    run_id = f"{args.period}_{args.project}"
    run_dir = args.out / run_id
    run_dir.mkdir(parents=True, exist_ok=True)

    manifest = prompt_manifest()
    log.info(
        "Prompt version %s (code %s)",
        manifest["prompt_version"],
        manifest["code_version"],
    )
    store = ProjectStore(args.project, getattr(args, "projects_dir", PROJECTS_DIR))
    waivers = store.load_waivers()
    previous = store.previous_audit(args.period)
    log.info(
        "Dự án %s: %d ngoại lệ, kỳ chính thức trước: %s",
        args.project,
        len(waivers.waivers),
        previous["period"] if previous else "(chưa có)",
    )

    log.info("Parsing input...")
    state = {
        "run_id": run_id,
        "project_name": args.project,
        "period": args.period,
        "use_llm": not args.no_llm,
        "use_result_cache": get_settings().result_cache
        and not getattr(args, "no_cache", False),
        "input_files": {
            k: str(v)
            for k, v in (("sad", args.sad), ("lld", args.lld), ("sizing", args.sizing))
            if v
        },
        "sad": parse_document(args.sad) if args.sad else None,
        "lld": parse_document(args.lld) if args.lld else None,
        "sizing_input": parse_sizing(args.sizing) if args.sizing else None,
        "prompt_version": manifest["prompt_version"],
        "checklist_version": manifest["checklist_version"],
        "agent_prompt_hashes": manifest["agent_hashes"],
        "code_version": manifest["code_version"],
        "results": [],
        "llm_calls": [],
        "waivers": waivers,
        "previous_audit": previous,
    }

    for kind in ("sad", "lld"):
        if (doc := state[kind]) and doc.parse_report:
            pr = doc.parse_report
            log.info(
                "%s: %d section, độ phủ parse %s, %d hình",
                kind.upper(),
                pr.headings,
                f"{pr.coverage:.1%}" if pr.coverage is not None else "n/a",
                pr.images,
            )
            for w in pr.warnings:
                log.warning("%s: %s", kind.upper(), w)

    log.info("Running audit graph (llm=%s)...", state["use_llm"])
    with _mlflow_run(run_id, args, manifest) if track else _NullCtx():
        final = build_graph().invoke(state)
        report: AuditReport = final["report"]

        parsed = {
            k: (final[k].model_dump(mode="json") if final.get(k) else None)
            for k in ("sad", "lld", "sizing_input", "sizing_result")
        }
        _write(
            run_dir / "parsed_input.json",
            json.dumps(parsed, ensure_ascii=False, indent=2),
        )
        _write(run_dir / "audit_report.json", report.model_dump_json(indent=2))
        _write(run_dir / "audit_report.md", render_markdown(report))
        _write(
            run_dir / "prompt_manifest.json",
            json.dumps(manifest, ensure_ascii=False, indent=2),
        )
        _write_llm_calls(run_dir / "llm_calls", final.get("llm_calls", []))
        if track:
            _mlflow_log(report, run_dir)

    log.info(
        "Done -> %s (verdict=%s, criteria=%d, defects=%d)",
        run_dir,
        report.verdict,
        len(report.results),
        len(report.defects()),
    )
    return report


def _write(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")


def _write_llm_calls(call_dir: Path, calls: list[dict]) -> None:
    """Mỗi lần gọi LLM -> 1 file: prompt gửi đi, phản hồi thô, token, latency, lỗi."""
    shutil.rmtree(
        call_dir, ignore_errors=True
    )  # chạy lại cùng run_id: xoá bản ghi cũ để không lẫn
    if not calls:
        return
    call_dir.mkdir(parents=True)
    for c in calls:
        _write(
            call_dir / f"{c['agent']}.json",
            json.dumps(c, ensure_ascii=False, indent=2, default=str),
        )


# ---------------------------------------------------------------- MLflow (tuỳ chọn)


class _NullCtx:
    def __enter__(self):
        return None

    def __exit__(self, *exc):
        return False


def _mlflow_run(run_id: str, args: argparse.Namespace, manifest: dict):
    s = get_settings()
    if not s.mlflow_tracking_uri:
        return _NullCtx()
    import mlflow

    mlflow.set_tracking_uri(s.mlflow_tracking_uri)
    mlflow.set_experiment(s.mlflow_experiment)
    if not args.no_llm:
        mlflow.langchain.autolog()  # trace từng LLM call / node
    run = mlflow.start_run(run_name=run_id)
    mlflow.log_params(
        {
            "project": args.project,
            "period": args.period,
            "use_llm": not args.no_llm,
            **mlflow_version_params(manifest),
        }
    )
    return run


def mlflow_version_params(manifest: dict) -> dict:
    """Params chung cho cả run thẩm định và run eval: model, version prompt/code, ngưỡng
    sizing."""
    s = get_settings()
    return {
        "llm_provider": s.llm_provider,
        "llm_model": s.llm_model,
        "llm_effort": s.llm_effort or "default",
        "prompt_cache": s.prompt_cache,
        "prompt_version": manifest["prompt_version"],
        "checklist_version": manifest["checklist_version"],
        "code_version": manifest["code_version"] or "unknown",
        **{f"prompt.{k}": v for k, v in manifest["agent_hashes"].items()},
        **{f"sizing.{k}": v for k, v in s.sizing.model_dump().items()},
    }


def _mlflow_log(report: AuditReport, run_dir: Path) -> None:
    if not get_settings().mlflow_tracking_uri:
        return
    import mlflow

    mlflow.log_metrics({f"status_{k}": v for k, v in report.count_by_status().items()})
    mlflow.log_metrics(
        {f"defects_{k}": v for k, v in report.count_defects_by_severity().items()}
    )
    if report.score and report.score.overall.score is not None:
        mlflow.log_metrics(
            {
                "compliance_score": report.score.overall.score,
                "compliance_coverage": report.score.overall.coverage or 0,
            }
        )
    if report.llm_usage:
        mlflow.log_metrics(
            {f"llm_{k}": v for k, v in report.llm_usage.model_dump().items()}
        )
    mlflow.set_tag("verdict", report.verdict)
    mlflow.log_artifacts(str(run_dir))  # gồm prompt_manifest.json và llm_calls/


def main(argv=None) -> int:
    args = parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    report = run(args)
    print(f"\nKết luận: {report.verdict} | {report.count_by_status()}")
    print(f"Báo cáo: {args.out / report.run_id / 'audit_report.md'}")
    print(
        f"Duyệt và chốt: python -m src.review.cli todo --project {args.project} "
        f"--period {args.period}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
