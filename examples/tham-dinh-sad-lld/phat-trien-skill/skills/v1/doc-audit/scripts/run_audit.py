"""Chạy một lần thẩm định SAD / LLD / Sizing và ghi kết quả theo output slot của agent
card (SKILL.md).

Ví dụ:
    python scripts/run_audit.py --project GenSlide --period 2026-H2 \\
        --sad sad.docx --lld lld.docx --sizing sizing.xlsx --output-dir out/

    # chỉ lớp deterministic, không gọi LLM, không gửi tài liệu đi đâu
    python scripts/run_audit.py --project GenSlide --sad sad.docx --no-llm \
        --output-dir out/

Khoá API chỉ đọc từ biến môi trường (ANTHROPIC_API_KEY / OPENAI_API_KEY), không nhận
qua tham số dòng lệnh.

Kết quả trong --output-dir:
    result.json            kết luận theo tiêu chí (slot `result`,
                           schema: references/output-schema.md)
    bao-cao-tham-dinh.md   báo cáo đọc trực tiếp (slot `artifact-1`)
    outputs.json           manifest: verdict, số tiêu chí theo trạng thái, đường dẫn
                           từng slot
    work/<kỳ>_<dự án>/     parsed_input.json, prompt_manifest.json,
                           llm_calls/ (CHỨA NGUYÊN VĂN tài liệu)
Manifest cũng được in ra stdout (một dòng JSON cuối cùng).
"""

from __future__ import annotations

import argparse
import io
import json
import logging
import os
import shutil
import sys
from datetime import date
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent

# providerTypes của card -> LLM_PROVIDER của pipeline
PROVIDERS = {
    "anthropic_api": "anthropic",
    "claude_cli": "claude_cli",
    "openai_api": "openai",
}
DOC_FORMATS = {".docx", ".pdf", ".md"}
SIZING_FORMATS = {".xlsx", ".docx"}
MAX_INPUT_MB = 50
# maxBytes của output slot (khớp agent card trong SKILL.md)
SLOT_LIMITS = {"result": 4 * 1024 * 1024, "artifact-1": 2 * 1024 * 1024}
RESULT_FILE = "result.json"
REPORT_FILE = "bao-cao-tham-dinh.md"


def current_period(d: date | None = None) -> str:
    """Kỳ thẩm định của ngày `d` (mặc định hôm nay): "<năm>-H1" hoặc "<năm>-H2"."""
    d = d or date.today()
    return f"{d.year}-H{1 if d.month <= 6 else 2}"


def parse_args(argv=None) -> argparse.Namespace:
    """Đọc tham số dòng lệnh."""
    p = argparse.ArgumentParser(
        description="Thẩm định SAD / LLD / Sizing theo checklist C4"
    )
    g = p.add_argument_group("input (cần ít nhất một trong sad / lld / sizing)")
    g.add_argument(
        "--sad", type=Path, help="Tài liệu kiến trúc giải pháp: .docx / .pdf / .md"
    )
    g.add_argument(
        "--lld", type=Path, help="Tài liệu thiết kế chi tiết: .docx / .pdf / .md"
    )
    g.add_argument("--sizing", type=Path, help="Tài liệu sizing hạ tầng: .xlsx / .docx")
    g.add_argument(
        "--waivers",
        type=Path,
        help="waivers.yaml: ngoại lệ hội đồng đã duyệt cho dự án (tuỳ chọn)",
    )

    o = p.add_argument_group("option")
    o.add_argument(
        "--project",
        "--ma-du-an",
        dest="project",
        required=True,
        help="Mã dự án, VD GenSlide (chữ, số, - _)",
    )
    o.add_argument(
        "--period",
        "--ky",
        dest="period",
        default=current_period(),
        help="Kỳ thẩm định YYYY-H1|H2, mặc định kỳ hiện tại",
    )
    o.add_argument(
        "--projects-dir",
        type=Path,
        help="Thư mục dữ liệu dự án có sẵn "
        "(waivers.yaml, audit_log.jsonl của các kỳ trước). "
        "Không dùng cùng --waivers",
    )
    o.add_argument(
        "--no-llm",
        "--khong-llm",
        dest="no_llm",
        action="store_true",
        help="Chỉ chạy kiểm tra deterministic (không gọi LLM)",
    )
    o.add_argument(
        "--no-cache", action="store_true", help="Không dùng lại câu trả lời LLM đã lưu"
    )

    llm = p.add_argument_group("LLM (mặc định lấy từ biến môi trường / scripts/.env)")
    llm.add_argument(
        "--provider",
        choices=sorted(PROVIDERS),
        help="anthropic_api | claude_cli | openai_api",
    )
    llm.add_argument("--model", help="VD claude-sonnet-5-5")
    llm.add_argument("--base-url", help="Endpoint/gateway của provider (tuỳ chọn)")
    llm.add_argument("--effort", choices=["low", "medium", "high", "xhigh", "max"])

    p.add_argument("--output-dir", type=Path, required=True, help="Thư mục ghi kết quả")
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args(argv)

    if not (args.sad or args.lld or args.sizing):
        p.error("Cần ít nhất một trong --sad / --lld / --sizing")
    for key, formats in (
        ("sad", DOC_FORMATS),
        ("lld", DOC_FORMATS),
        ("sizing", SIZING_FORMATS),
    ):
        f: Path | None = getattr(args, key)
        if not f:
            continue
        if not f.is_file():
            p.error(f"--{key}: không tìm thấy file {f}")
        if f.suffix.lower() not in formats:
            p.error(
                f"--{key}: định dạng {f.suffix} không hỗ trợ, "
                f"cần một trong {sorted(formats)}"
            )
        if f.stat().st_size > MAX_INPUT_MB * 1024 * 1024:
            p.error(f"--{key}: file lớn hơn {MAX_INPUT_MB} MB")
    if args.waivers and args.projects_dir:
        p.error("--waivers và --projects-dir không dùng cùng nhau")
    if args.waivers and not args.waivers.is_file():
        p.error(f"--waivers: không tìm thấy file {args.waivers}")
    return args


def configure_llm(args: argparse.Namespace) -> None:
    """Đặt biến môi trường trước khi import pipeline (Settings đọc env một lần)."""
    if args.provider:
        os.environ["LLM_PROVIDER"] = PROVIDERS[args.provider]
    if args.model:
        os.environ["LLM_MODEL"] = args.model
    if args.effort:
        os.environ["LLM_EFFORT"] = args.effort
    if args.base_url:
        provider = os.environ.get("LLM_PROVIDER", "anthropic")
        os.environ[
            "OPENAI_BASE_URL" if provider == "openai" else "ANTHROPIC_BASE_URL"
        ] = args.base_url


def main(argv=None) -> int:
    """Chạy thẩm định, ghi result.json / báo cáo / outputs.json; trả mã thoát."""
    # Windows: console mặc định không phải UTF-8
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8")
    args = parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        stream=sys.stderr,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    configure_llm(args)

    out_dir = args.output_dir.resolve()
    work_dir = out_dir / "work"
    work_dir.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("CACHE_DIR", str(out_dir / ".cache"))

    projects_dir = args.projects_dir
    if args.waivers or not projects_dir:
        projects_dir = work_dir / "projects"
        target = projects_dir / args.project / "waivers.yaml"
        target.parent.mkdir(parents=True, exist_ok=True)
        if args.waivers:
            shutil.copyfile(args.waivers, target)
        elif target.exists():
            # chạy lại cùng --output-dir: không giữ ngoại lệ của lần trước
            target.unlink()

    sys.path.insert(0, str(SCRIPTS_DIR))
    # import sau khi đặt env
    from src.main import run
    from src.reporters.markdown_gen import render_markdown

    ns = argparse.Namespace(
        project=args.project,
        period=args.period,
        sad=args.sad,
        lld=args.lld,
        sizing=args.sizing,
        out=work_dir,
        no_llm=args.no_llm,
        no_cache=args.no_cache,
        projects_dir=projects_dir,
        verbose=args.verbose,
    )
    try:
        report = run(ns, track=False)
    except ValueError as e:  # mã dự án / kỳ / waivers.yaml không hợp lệ
        print(json.dumps({"status": "failed", "error": str(e)}, ensure_ascii=False))
        return 2

    result_path = out_dir / RESULT_FILE
    report_path = out_dir / REPORT_FILE
    result_path.write_text(report.model_dump_json(indent=2), encoding="utf-8")
    report_path.write_text(render_markdown(report), encoding="utf-8")

    warnings = [
        f"{slot}: {path.name} {path.stat().st_size} byte "
        f"vượt maxBytes {SLOT_LIMITS[slot]}"
        for slot, path in (("result", result_path), ("artifact-1", report_path))
        if path.stat().st_size > SLOT_LIMITS[slot]
    ]
    usage = report.llm_usage
    manifest = {
        "status": "completed",
        "run_id": report.run_id,
        "verdict": report.verdict,
        "counts": report.count_by_status(),
        "defects_by_severity": report.count_defects_by_severity(),
        "not_assessed": len(report.not_assessed),
        "llm": {
            "used": not args.no_llm,
            "calls": usage.calls if usage else 0,
            "failed_calls": usage.failed_calls if usage else 0,
        },
        "outputs": {"result": str(result_path), "artifact-1": str(report_path)},
        "work_dir": str(work_dir / report.run_id),
        "warnings": warnings,
    }
    (out_dir / "outputs.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(manifest, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
