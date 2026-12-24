"""Agent A2A của skill doc-audit: chạy pipeline LangGraph của skill cho một lệnh của nền
tảng.

    agent:
      class: scripts/doc_audit_agent.py:DocAuditAgent

`review(ctx)` (skillops gọi cho mỗi lệnh):

    đọc       parse_document (SAD, LLD), parse_sizing; waivers.yaml của lệnh
    chấm      build_graph(): đọc hình -> validator deterministic -> định tuyến tài liệu
    dài
              -> 4 reviewer LLM song song (sad, lld, sizing, cross) -> aggregate (ngoại
              lệ, verdict)
    đầu ra    96 ItemResult (khe result), báo cáo .md (artifact-1), AuditReport .json
    (artifact-2)

LLM của lượt là `ctx.llm` (directLlm của lệnh, hoặc model của agent khi eval / serve
thử), đưa vào
pipeline qua state["llm_run"] (src/agents/llm.py RunLlm): không đụng Settings toàn cục
nên nhiều lượt
với khoá khác nhau chạy song song được trong một tiến trình.

Giao thức A2A, tải tệp, usage, huỷ, ghi khe là việc của skillops (TaskExecutor).
"""

from __future__ import annotations

import importlib
import os
import sys
import tempfile
import threading
from collections import Counter
from datetime import date
from functools import cached_property
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from langchain_core.callbacks import BaseCallbackHandler

from skillops import BaseAgent
from skillops.a2a.errors import input_invalid, internal, invalid_command, replace_input
from skillops.a2a.runtime import Artifact, Canceled, ReviewResult, RunContext
from skillops.utils import LogManager

log = LogManager().get_logger(__name__)

CRITERIA_SET = "c4-arch-checklist-96"
DOCS = ("sad", "lld", "sizing")
DOC_NAMES = {"sad": "SAD", "lld": "LLD", "sizing": "Sizing"}
FORMATS = {
    "sad": (".docx", ".pdf", ".md"),
    "lld": (".docx", ".pdf", ".md"),
    "sizing": (".xlsx", ".docx"),
}
REVIEWERS = ("sad_agent", "lld_agent", "sizing_agent", "cross_doc_agent")
VERDICTS = {
    "PASS": "pass",
    "FAIL": "fail",
    "MISSING": "fail",
    "NA": "na",
    "NEEDS_REVIEW": "needs_human",
}
STEPS = {
    "read_figures": "Đã đọc hình (sơ đồ) trong tài liệu",
    "preprocess": "Đã chạy kiểm tra deterministic (section bắt buộc, tính lại sizing)",
    "index_docs": "Đã lập chỉ mục tài liệu dài",
}
JSON = "application/json"
# claude -p như bản gốc (src/agents/llm.py ClaudeCLIChatModel): không nạp settings,
# MCP, hook của máy chạy
CLI_ISOLATION = [
    "--setting-sources",
    "",
    "--strict-mcp-config",
    "--settings",
    '{"disableAllHooks": true}',
]


class DocAuditAgent(BaseAgent):
    """Thẩm định SAD / LLD / Sizing theo checklist C4 96 tiêu chí."""

    _import_lock = threading.Lock()

    # ---------- thành phần của skill ----------
    @cached_property
    def pipeline(self) -> SimpleNamespace:
        """Các module của pipeline (scripts/src) CỦA VERSION NÀY.

        Pipeline import tuyệt đối `src.*`: nạp lại nếu `src` đang có trong tiến trình là
        của
        thư mục skill khác (eval hai version trong một tiến trình)."""
        scripts = (self.skill_dir / "scripts").resolve()
        with self._import_lock:
            loaded = sys.modules.get("src")
            if (
                loaded is not None
                and Path(loaded.__path__[0]).resolve().parent != scripts
            ):
                for name in [
                    n for n in sys.modules if n == "src" or n.startswith("src.")
                ]:
                    del sys.modules[name]
            if str(scripts) not in sys.path:
                sys.path.insert(0, str(scripts))
            self._settings_env()
            mods = {
                name: importlib.import_module(f"src.{path}")
                for name, path in (
                    ("config", "config"),
                    ("graph", "agents.graph"),
                    ("llm", "agents.llm"),
                    ("versioning", "agents.versioning"),
                    ("checklist", "checklist.models"),
                    ("doc_parser", "parsers.doc_parser"),
                    ("sizing_parser", "parsers.sizing_parser"),
                    ("markdown", "reporters.markdown_gen"),
                    ("waivers", "waivers.models"),
                )
            }
            mods["config"].get_settings.cache_clear()
            return SimpleNamespace(**mods)

    def _settings_env(self) -> None:
        """Cấu hình pipeline đọc từ môi trường (pydantic Settings), đặt trước khi
        import.

        Cache đọc lướt / chuyển hình theo nội dung: agent.options.cache_dir, mặc định
        thư mục tạm
        của tiến trình. Không dùng lại câu trả lời LLM giữa các lượt
        (RESULT_CACHE=false): eval lại
        không tốn AI là nhờ cache của model claude-cli (agent.options.cache_dir của
        model).
        """
        opts = self.options
        cache = (
            self.option_path("pipeline_cache_dir")
            if opts.get("pipeline_cache_dir")
            else Path(tempfile.mkdtemp(prefix="doc-audit-cache-"))
        )
        os.environ["CACHE_DIR"] = str(cache)
        os.environ["RESULT_CACHE"] = "false"
        os.environ["FIGURES"] = "true" if opts.get("figures", True) else "false"
        if opts.get("max_doc_chars"):
            os.environ["MAX_DOC_CHARS"] = str(int(opts["max_doc_chars"]))

    @cached_property
    def model(self) -> Any:
        """Chat model của agent.model, cho eval / serve thử (deploy dùng directLlm)."""
        name = self.config.model
        prefix, _, model = name.partition(":")
        if prefix == "claude-cli":
            from skillops.claude_cli import ClaudeCliChatModel

            opts = self.options
            return ClaudeCliChatModel(
                model=model or None,
                extra_args=CLI_ISOLATION,
                timeout_s=int(opts.get("cli_timeout_s", 900)),
                cache_dir=(
                    str(self.option_path("cache_dir"))
                    if opts.get("cache_dir")
                    else None
                ),
            )
        if prefix == "offline":
            return None
        from langchain.chat_models import init_chat_model

        return init_chat_model(name)

    def predict(self, text: str) -> dict[str, Any]:
        """Không hỗ trợ: skill cần tệp tài liệu, chỉ chạy qua A2A."""
        raise NotImplementedError(
            "doc-audit chỉ chạy qua A2A (review); eval dùng eval.mode: a2a"
        )

    # ---------- một lượt ----------
    def review(self, ctx: RunContext) -> ReviewResult:
        """Chấm một bộ SAD / LLD / Sizing."""
        serialize_progress(ctx)
        p = self.pipeline
        opts = ctx.options
        project = str(opts.get("ma-du-an") or "").strip()
        period = str(opts.get("ky") or "").strip() or current_period()
        use_llm = not truthy(opts.get("khong-llm"))
        log.info(
            "doc_audit.options",
            "Tuỳ chọn của lệnh",
            ma_du_an=project[:64],
            ky=period[:16],
            khong_llm=repr(opts.get("khong-llm"))[:32],
            use_llm=use_llm,
            mode=str(ctx.cmd.correlation.get("mode") or ""),
        )
        if not project:
            raise invalid_command("Thiếu tuỳ chọn ma-du-an (mã dự án)")
        try:
            p.waivers.ProjectStore(project, ctx.work)
            p.waivers.period_key(period)
        except ValueError as e:
            raise invalid_command(str(e)) from e

        files = {k: ctx.file(k) for k in DOCS}
        if files["sad"] is None:  # ô subject duy nhất của card, requirement: required
            raise input_invalid(
                "INPUT-001",
                "Thiếu tài liệu kiến trúc giải pháp (SAD)",
                user_action=replace_input(
                    "sad",
                    "Tải lên SAD cần thẩm định",
                    "SAD bắt buộc; LLD, Sizing nên có để chấm đủ 96 tiêu chí.",
                ),
            )
        state = self._read(ctx, files, project, period, use_llm)
        ctx.check()
        got = ", ".join(DOC_NAMES[k] for k in DOCS if files[k])
        ctx.progress("read_completed", f"Đã đọc {got}")

        tracker = None
        if use_llm:
            llm = ctx.llm
            if llm is None:
                raise internal("Agent chưa có model để gọi AI (agent.model: offline)")
            tracker = CallTracker(ctx)
            state["llm_run"] = run_llm(p.llm.RunLlm, llm, ctx.model_name, tracker)
        ctx.progress("scoring_started", "Chấm theo checklist C4 96 tiêu chí")
        final = self._run_graph(ctx, state)
        report = final["report"]
        if tracker is not None:
            tracker.raise_if_fatal(report)
        items = self._items(report, files, use_llm)
        artifacts = {
            "artifact-1": Artifact.text(p.markdown.render_markdown(report)),
            "artifact-2": Artifact(
                report.model_dump_json(indent=1).encode("utf-8"), JSON
            ),
        }
        log.info(
            "doc_audit.done",
            "Xong lượt",
            verdict=report.verdict,
            items=dict(Counter(i["verdict"] for i in items)),
            llm_calls=ctx.usage.calls,
            llm_failed=ctx.usage.failed,
        )
        return ReviewResult(items, artifacts=artifacts)

    def _read(
        self,
        ctx: RunContext,
        files: dict[str, Path | None],
        project: str,
        period: str,
        use_llm: bool,
    ) -> dict[str, Any]:
        """Parse tài liệu, nạp ngoại lệ của lệnh -> state đầu vào của graph (như
        src.main.run).
        """
        p = self.pipeline
        parsed: dict[str, Any] = {}
        for key, path in files.items():
            if path is None:
                continue
            fmt = file_format(ctx.file_format(key), ctx.cmd.file(key), path)
            log.info(
                "doc_audit.input",
                "Nhận tệp",
                key=key,
                name=str((ctx.cmd.file(key) or {}).get("name") or "")[:120],
                declared=ctx.file_format(key),
                detected=fmt,
                size=path.stat().st_size,
            )
            if fmt not in FORMATS[key]:
                raise input_invalid(
                    "INPUT-002",
                    f"Tệp {DOC_NAMES[key]} có định dạng "
                    f"{fmt or '(không nhận ra)'} không hỗ trợ",
                    user_action=replace_input(
                        key,
                        f"Tải lại tệp {DOC_NAMES[key]}",
                        f"Cần một trong {', '.join(FORMATS[key])}.",
                    ),
                )
            if path.suffix.lower() != fmt:  # bộ đọc của pipeline chọn theo đuôi tệp
                path = path.rename(path.with_name(f"{path.stem}{fmt}"))
            try:
                parse = (
                    p.sizing_parser.parse_sizing
                    if key == "sizing"
                    else p.doc_parser.parse_document
                )
                parsed[key] = parse(path)
            except (
                Exception
            ) as e:  # tệp hỏng: python-docx / pypdf / openpyxl ném nhiều loại lỗi
                raise input_invalid(
                    "INPUT-002",
                    f"Không đọc được tệp {DOC_NAMES[key]} ({type(e).__name__})",
                    user_action=replace_input(
                        key,
                        f"Tải lại tệp {DOC_NAMES[key]}",
                        "Tệp phải mở được bằng Word / Excel.",
                    ),
                ) from e
            ctx.check()
        store = p.waivers.ProjectStore(project, ctx.work / "projects")
        if waivers := ctx.file("waivers"):
            store.dir.mkdir(parents=True, exist_ok=True)
            store.waivers_path.write_bytes(waivers.read_bytes())
        try:
            waiver_file = store.load_waivers()
        except Exception as e:  # yaml sai cú pháp / sai schema ngoại lệ
            raise input_invalid(
                "INPUT-002",
                f"waivers.yaml không hợp lệ: {str(e)[:300]}",
                user_action=replace_input(
                    "waivers",
                    "Sửa tệp ngoại lệ",
                    "Theo mẫu assets/waivers.example.yaml của skill.",
                ),
            ) from e
        if waiver_file.project_id != project:
            # project_id trong tệp ghi đè mã dự án: tệp của dự án khác sẽ miễn nhầm lỗi
            raise input_invalid(
                "INPUT-002",
                f"waivers.yaml của dự án {waiver_file.project_id[:64]!r}, "
                f"không phải {project!r}",
                user_action=replace_input(
                    "waivers",
                    "Chọn đúng tệp ngoại lệ của dự án",
                    "project_id trong waivers.yaml phải trùng Mã dự án của lượt.",
                ),
            )
        manifest = p.versioning.prompt_manifest()
        names = {
            k: (ctx.cmd.file(k) or {}).get("name") or path.name
            for k, path in files.items()
            if path
        }
        return {
            "run_id": f"{period}_{project}",
            "project_name": project,
            "period": period,
            "use_llm": use_llm,
            "use_result_cache": False,
            "input_files": names,
            "sad": parsed.get("sad"),
            "lld": parsed.get("lld"),
            "sizing_input": parsed.get("sizing"),
            "prompt_version": manifest["prompt_version"],
            "checklist_version": manifest["checklist_version"],
            "agent_prompt_hashes": manifest["agent_hashes"],
            "code_version": manifest["code_version"],
            "results": [],
            "llm_calls": [],
            "waivers": waiver_file,
            "previous_audit": None,
        }

    def _run_graph(self, ctx: RunContext, state: dict[str, Any]) -> dict[str, Any]:
        """Chạy graph, báo tiến độ sau mỗi node; huỷ có hiệu lực giữa các node."""
        graph = self.pipeline.graph.build_graph()
        total = len(self.pipeline.checklist.get_checklist().criteria)
        report = None
        done = 0
        for update in graph.stream(state, stream_mode="updates"):
            ctx.check()
            for node, out in update.items():
                out = out or {}
                if node in REVIEWERS:
                    done += len(out.get("results") or [])
                    ctx.progress(
                        "scoring_progress",
                        f"Xong nhóm {node.removesuffix('_agent').upper()}",
                        min(done, total),
                        total,
                    )
                elif node == "preprocess":
                    done += len(out.get("results") or [])
                    ctx.progress(
                        "scoring_progress", STEPS[node], min(done, total), total
                    )
                elif node in STEPS:
                    ctx.progress("scoring_progress", STEPS[node])
                elif node == "aggregate":
                    report = out.get("report")
        if report is None:
            raise internal("Pipeline không trả báo cáo (aggregate)")
        return {"report": report}

    # ---------- đầu ra ----------
    def _items(
        self, report: Any, files: dict[str, Path | None], use_llm: bool
    ) -> list[dict[str, Any]]:
        """96 ItemResult theo thứ tự checklist."""
        checklist = self.pipeline.checklist.get_checklist()
        version = f"{CRITERIA_SET}@{(report.checklist_version or '')[:8]}"[:64]
        by_id = {r.criterion_id: r for r in report.results}
        out = []
        for c in checklist.criteria:
            if (r := by_id.get(c.id)) is not None:
                out.append(item_of(r, version))
            else:
                out.append(not_assessed(c, files, use_llm, version))
        return out


def file_format(declared: str, entry: dict[str, Any] | None, path: Path) -> str:
    """Đuôi tệp (".docx"...) theo thứ tự tin cậy: `format` của lệnh, đuôi của `name`
    trong lệnh, đuôi tệp đã tải, chữ ký đầu tệp. BE có thể gửi tên không đuôi."""
    known = {f for formats in FORMATS.values() for f in formats}
    candidates = [
        f".{declared.strip().lower().lstrip('.')}" if declared else "",
        Path(str((entry or {}).get("name") or "")).suffix.lower(),
        path.suffix.lower(),
    ]
    for fmt in candidates:
        if fmt in known:
            return fmt
    return sniff(path) or next((c for c in candidates if c), "")


def sniff(path: Path) -> str:
    """Đuôi tệp theo nội dung: PDF, gói OOXML (docx / xlsx), văn bản UTF-8 (md)."""
    import zipfile

    head = path.read_bytes()[:4096]
    if head.startswith(b"%PDF"):
        return ".pdf"
    if head.startswith(b"PK"):
        try:
            with zipfile.ZipFile(path) as zf:
                names = set(zf.namelist())
        except zipfile.BadZipFile:
            return ""
        return _ooxml_format(names)
    try:
        head.decode("utf-8")
    except UnicodeDecodeError:
        return ""
    return ".md" if head.strip() else ""


def _ooxml_format(names: set[str]) -> str:
    """Đuôi tệp của gói OOXML theo danh sách phần trong zip: docx / xlsx, khác -> ""."""
    if "word/document.xml" in names:
        return ".docx"
    if "xl/workbook.xml" in names:
        return ".xlsx"
    return ""


def item_of(r: Any, version: str) -> dict[str, Any]:
    """CriterionResult -> ItemResult của hợp đồng."""
    status = r.status.value
    verdict = VERDICTS[status]
    reason = " ".join(
        x for x in (r.observed and f"Tài liệu: {r.observed}", r.reason) if x
    )
    if r.disposition:
        reason += f" [Ngoại lệ {r.waiver_id or ''}: {r.disposition}]"
    evidence = [
        {
            "docRef": e.document,
            "location": e.location[:300],
            "quote": e.quote[:2000],
            "citationValid": bool(e.verified),
        }
        for e in r.evidence
    ]
    if verdict in ("pass", "fail") and not evidence:
        # MISSING / kiểm tra deterministic: không có trích dẫn, ghi điều đã quan sát
        where = "cả tài liệu" if status == "MISSING" else "kiểm tra của code"
        evidence = [
            {
                "docRef": r.document if r.document != "cross" else "sad",
                "location": f"{r.document.upper()} ({where})",
                "quote": (r.observed or r.reason or "Không đề cập")[:2000],
                "citationValid": False,
            }
        ]
    if r.method == "deterministic":
        grade, source = "A", "rule"
    else:
        grade = "B" if any(e.verified for e in r.evidence) else "C"
        source = "human_pending" if "agent_error" in r.flags else "ai"
    item: dict[str, Any] = {
        "criterionCode": r.criterion_id,
        "verdict": verdict,
        "source": source,
        "reason": (reason or status)[:4000],
        "criteriaSetVersion": version,
        "redLight": bool(r.is_open_defect and r.severity.value == "critical"),
        "evidenceGrade": grade,
        "evidence": evidence,
    }
    if verdict == "fail":
        item["fixSuggestion"] = (
            r.recommendation or r.reason or "Bổ sung nội dung theo tiêu chí"
        )[:4000]
    if verdict == "needs_human":
        item["needsHumanDetail"] = {
            "decisionNeeded": f"Kết luận tiêu chí {r.criterion_id}: {r.title}"[:1000],
            "documentSays": (r.observed or "Chưa có trích dẫn kiểm chứng được")[:2000],
            "unclear": (r.reason or ", ".join(r.flags) or "Agent không đủ căn cứ")[
                :1000
            ],
            "suggestion": (
                f"Cờ: {', '.join(r.flags)}. Đối chiếu tài liệu gốc rồi chốt kết luận"
                if r.flags
                else "Đối chiếu tài liệu gốc rồi chốt kết luận"
            )[:1000],
        }
    return item


def not_assessed(
    c: Any, files: dict[str, Path | None], use_llm: bool, version: str
) -> dict[str, Any]:
    """Tiêu chí không được chấm: thiếu tài liệu (not_reviewed) hoặc chạy không LLM
    (not_evaluated).
    """
    needed = list(c.compare) if c.document == "cross" else [c.document]
    missing = [d for d in needed if not files.get(d)]
    base = {
        "criterionCode": c.id,
        "source": "rule",
        "criteriaSetVersion": version,
        "redLight": False,
        "evidence": [],
        "evidenceGrade": "C",
    }
    if missing:
        names = ", ".join(DOC_NAMES[d] for d in missing)
        return base | {
            "verdict": "not_reviewed",
            "reason": f"Chưa xét: thiếu tài liệu {names}",
            "missingInputs": [
                {
                    "inputKey": d,
                    "label": DOC_NAMES[d],
                    "reason": f"Tiêu chí {c.id} cần tài liệu {DOC_NAMES[d]}",
                }
                for d in missing
            ],
        }
    why = (
        "Chạy chế độ chỉ kiểm tra deterministic (không gọi AI)"
        if not use_llm
        else "Agent không chấm được tiêu chí này"
    )
    return base | {"verdict": "not_evaluated", "reason": why}


# ---------- LLM của lượt ----------
class CallTracker(BaseCallbackHandler):
    """Gắn vào model của lượt: dừng lời gọi khi nền tảng đã huỷ, giữ lỗi xác thực của
    nhà cung cấp.

    Pipeline nuốt lỗi của từng lời gọi LLM (tiêu chí thành NEEDS_REVIEW, cờ
    agent_error); khoá sai
    thì mọi lời gọi đều hỏng nên phải báo AGT-003 thay vì trả 96 tiêu chí "cần người
    kiểm tra".
    """

    raise_error = True  # ngoại lệ ở on_chat_model_start làm lời gọi dừng

    def __init__(self, ctx: RunContext) -> None:
        """ctx: lượt đang chạy."""
        super().__init__()
        self.ctx = ctx
        self.auth_error: BaseException | None = None
        self.errors = 0

    def on_chat_model_start(
        self, serialized: Any, messages: Any, **kwargs: Any
    ) -> None:
        """Huỷ rồi thì không gọi tiếp."""
        if self.ctx.canceled():
            raise Canceled()

    def on_llm_error(self, error: BaseException, **kwargs: Any) -> None:
        """Đếm lỗi; giữ lỗi đầu tiên mà nhà cung cấp từ chối khoá."""
        self.errors += 1
        if self.auth_error is None and isinstance(error, self.ctx.env.auth_errors):
            self.auth_error = error

    def raise_if_fatal(self, report: Any) -> None:
        """Sau graph: lỗi xác thực -> ném lại (AGT-003); mọi lời gọi đều lỗi ->
        internal.
        """
        self.ctx.check()
        if self.auth_error is not None:
            raise self.auth_error
        usage = report.llm_usage
        if usage and usage.calls and usage.failed_calls == usage.calls:
            raise internal("Mọi lời gọi AI đều lỗi", retryable=True)


def run_llm(cls: Any, llm: Any, model_name: str, tracker: CallTracker) -> Any:
    """RunLlm của pipeline: một model cho mọi role (model do kết nối AI của lệnh quyết),
    đọc hình
    chỉ khi gửi được ảnh (Messages API của Anthropic)."""
    llm = with_callback(llm, tracker)
    provider = provider_of(llm)
    if provider == "claude_cli" and llm.extra_args != CLI_ISOLATION:
        llm = llm.model_copy(update={"extra_args": [*llm.extra_args, *CLI_ISOLATION]})
        llm.model_post_init(None)  # dựng lại bộ gọi CLI với cờ mới
    name = model_name or str(
        getattr(llm, "model", "") or getattr(llm, "model_name", "") or provider
    )
    vision = llm if provider == "anthropic" else None
    return cls(main=llm, provider=provider, model=name, vision=vision)


def provider_of(llm: Any) -> str:
    """anthropic | claude_cli | <tên lớp> theo kiểu chat model."""
    names = {c.__name__ for c in type(llm).__mro__}
    if "ClaudeCliChatModel" in names:
        return "claude_cli"
    if "ChatAnthropic" in names:
        return "anthropic"
    return type(llm).__name__.lower()


def with_callback(llm: Any, handler: BaseCallbackHandler) -> Any:
    """Bản sao của model có thêm callback (giữ callback đếm usage của skillops)."""
    if not hasattr(llm, "model_copy"):
        return llm
    callbacks = list(getattr(llm, "callbacks", None) or [])
    return llm.model_copy(update={"callbacks": [*callbacks, handler]})


def serialize_progress(ctx: RunContext) -> None:
    """Callback tiến độ / usage gửi lần lượt khi nhiều luồng của pipeline cùng gọi LLM.

    Không khoá thì ảnh chụp usage cũ có thể tới nền tảng sau ảnh chụp mới, trong khi hợp
    đồng
    đòi usage cộng dồn không giảm. Phải gọi trước khi dùng ctx.llm (callback giữ hàm báo
    usage).
    """
    lock = threading.RLock()
    for name in ("progress", "report_usage"):
        send = getattr(ctx, name)

        def locked(*args: Any, _send: Any = send, **kwargs: Any) -> None:
            with lock:
                _send(*args, **kwargs)

        setattr(ctx, name, locked)


def current_period(d: date | None = None) -> str:
    """Nửa năm hiện tại: YYYY-H1 / YYYY-H2."""
    d = d or date.today()
    return f"{d.year}-H{1 if d.month <= 6 else 2}"


def truthy(value: Any) -> bool:
    """Tuỳ chọn boolean của lệnh (true / "true" / 1)."""
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "co", "có")
    return bool(value)
