"""Use case "Kiểm URD theo biểu mẫu": điều phối các bước trên lệnh ar.run.v1, chỉ nói
chuyện qua cổng (Protocol).
Không biết HTTP, git hay A2A — các cổng do lớp hạ tầng hiện thực, ghép ở app.py."""

from __future__ import annotations

import json
import logging
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from urd_agent.domain import (
    AI_DOC_SCHEMA,
    AI_DOC_SYSTEM,
    AI_SECTION_SCHEMA,
    AI_SECTION_SYSTEM,
    AgentError,
    AiOpinion,
    Document,
    LlmError,
    Masker,
    Section,
    Template,
    Usage,
    ai_document_question,
    ai_section_question,
    bad_ai_key,
    internal,
    judge,
    merge_ai,
    render_report,
    replace_urd,
    result_document,
    section_body,
    two_opinions,
)

log = logging.getLogger(__name__)


# ── cổng ──────────────────────────────────────────────────────────────────────────────
class ObjectIO(Protocol):
    def get(self, ref: dict[str, Any]) -> bytes: ...
    def put(self, url: str, data: bytes, media: str) -> None: ...


class RepoFetcher(Protocol):
    def fetch(self, repo: dict[str, Any], dest: Path) -> str: ...


class Llm(Protocol):
    """Một phiên LLM của lượt chạy — qua gateway của nền tảng (via = gateway) hoặc gọi
    thẳng nhà cung cấp bằng kết nối AI nền tảng giao (via = direct). Lỗi → LlmError. Mỗi
    lần gọi trả Usage đúng số API LLM trả về.
    """

    model: str
    via: str

    def ask(
        self, system: str, user: str, schema: dict[str, Any], max_tokens: int = 0
    ) -> tuple[Any, Usage]: ...


class LlmFactory(Protocol):
    def for_task(
        self, execution: dict[str, Any], direct: dict[str, Any], bind: dict[str, str]
    ) -> Llm | None:
        """None: lệnh không có execution / directLlm (chấm bằng luật). Gateway lạ, có cả
        hai, phong bì sai → AgentError.
        bind = {commandId, agentCode, agentVersion}: phong bì khoá của directLlm phải
        đúng lượt này.
        """
        ...


class Progress(Protocol):
    """usage: usage cộng dồn (hợp đồng A2A 1.3.0) gửi kèm callback — nền tảng giữ ảnh
    chụp cuối cho sổ usage."""

    def __call__(
        self,
        milestone: str,
        label: str,
        done: int | None = None,
        total: int | None = None,
        usage: dict[str, Any] | None = None,
    ) -> None: ...


@dataclass(frozen=True)
class Outcome:
    ok: bool
    slots: tuple[str, ...] = ()
    error: dict[str, Any] | None = None


# ── lệnh ──────────────────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class RunCommand:
    """Phần của ar.run.v1 mà use case cần (dự thảo 7.1)."""

    raw: dict[str, Any]

    def file(self, key: str) -> dict[str, Any] | None:
        return next(
            (
                i["files"][0]
                for i in self.raw.get("inputs") or []
                if i.get("key") == key and i.get("files")
            ),
            None,
        )

    def slot_url(self, name: str) -> str | None:
        s = next(
            (
                s
                for s in (self.raw.get("output") or {}).get("slots") or []
                if s.get("name") == name
            ),
            None,
        )
        return s["url"] if s else None

    @property
    def repositories(self) -> list[dict[str, Any]]:
        return self.raw.get("repositories") or []

    @property
    def correlation(self) -> dict[str, Any]:
        return self.raw.get("correlation") or {}

    @property
    def options(self) -> dict[str, Any]:
        return self.raw.get("options") or {}

    @property
    def execution(self) -> dict[str, Any]:
        return self.raw.get("execution") or {}

    @property
    def direct_llm(self) -> dict[str, Any]:
        return self.raw.get("directLlm") or {}

    @property
    def bind(self) -> dict[str, str]:
        return {
            "commandId": str(self.correlation.get("commandId") or ""),
            "agentCode": str(self.raw.get("agentCode") or ""),
            "agentVersion": str(self.raw.get("agentVersion") or ""),
        }

    @property
    def error_url(self) -> str | None:
        return (self.raw.get("errorOutput") or {}).get("url")


# ── use case ──────────────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class AiLimits:
    """max_input_chars = 0: không tự cắt — gửi toàn văn, để model / gateway quyết
    (vượt → hỏi theo mục).
    max_output_tokens: trần token ra mỗi lời gọi, ≤ maxOutputTokens của phiên do nền
    tảng mở (8192).
    """

    max_input_chars: int = 0
    max_output_tokens: int = 8192


@dataclass(frozen=True)
class ReviewUrd:
    objects: ObjectIO
    repos: RepoFetcher
    llms: LlmFactory
    template: Template
    agent_version: str
    ai_limits: AiLimits = AiLimits()

    def execute(
        self, cmd: RunCommand, progress: Progress, canceled: Callable[[], bool]
    ) -> Outcome | None:
        """Chạy trọn một lệnh. Trả Outcome (đã ghi đầu ra / error.json); None nếu bị huỷ
        giữa chừng."""
        work = Path(tempfile.mkdtemp(prefix="urd-"))
        try:
            return self._review(cmd, progress, canceled, work)
        except AgentError as e:
            return self._fail(cmd, e)
        # bắt mọi lỗi lạ có chủ đích: báo internal, không lộ chi tiết
        except Exception as e:
            return self._fail(
                cmd, internal(f"Lỗi nội bộ của agent: {type(e).__name__}")
            )
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def _review(
        self,
        cmd: RunCommand,
        progress: Progress,
        canceled: Callable[[], bool],
        work: Path,
    ) -> Outcome | None:
        progress("read_started", "Đọc tài liệu URD")
        doc = self._read_urd(cmd)
        repo_lines = [
            self.repos.fetch(r, work) for r in cmd.repositories
        ]  # chỉ lấy về, báo thành công
        for line in repo_lines:
            progress("read_completed", f"Lấy kho: {line}"[:200])
        if not repo_lines:
            progress("read_completed", f"Đã đọc URD: {len(doc.headings)} mục")

        template, mask, items = self._template(cmd), Masker(), []
        for n, sec in enumerate(
            template.sections, 1
        ):  # luật: căn cứ đối chiếu + dự phòng
            if canceled():
                return None
            items.append(judge(sec, doc, template, mask, self.agent_version))
            progress(
                "scoring_progress",
                f"Luật đối chiếu mục {sec.title}",
                n,
                len(template.sections),
            )

        ai = AiStep(
            self.llms.for_task(cmd.execution, cmd.direct_llm, cmd.bind),
            doc,
            template,
            mask,
            self.ai_limits,
        )
        ai.report = lambda u: progress(
            "scoring_progress",
            f"Đã gọi AI {u['calls'] + u['failedCalls']} lần",
            usage=u,
        )
        try:
            return self._score_and_write(
                cmd, progress, canceled, template, mask, items, ai, repo_lines
            )
        except AgentError as e:  # token đã tốn vẫn phải báo (error.json.usage)
            e.usage = e.usage or ai.usage
            raise

    def _score_and_write(
        self,
        cmd: RunCommand,
        progress: Progress,
        canceled: Callable[[], bool],
        template: Template,
        mask: Masker,
        items: list[dict[str, Any]],
        ai: AiStep,
        repo_lines: list[str],
    ) -> Outcome | None:
        if ai.active and cmd.options.get("che-do-ai", "toan-van") == "toan-van":
            progress(
                "scoring_progress", "AI chấm toàn văn theo các tiêu chí của biểu mẫu"
            )
            items = ai.review_document(items)
        if ai.active and not ai.done:
            reviewed = ai.review_sections(items, progress, canceled)
            if reviewed is None:
                return None
            items = reviewed

        result_url = cmd.slot_url("result")
        if result_url is None:
            raise AgentError("invalid_command", "TASK-400", "score", "Thiếu khe result")
        self._put_json(result_url, result_document(cmd.correlation, items, ai.usage))
        slots = ["result"]
        report_url = cmd.slot_url("artifact-1")
        if report_url:
            self.objects.put(
                report_url,
                render_report(
                    template, items, repo_lines, mask.total, ai.summary
                ).encode(),
                "text/markdown",
            )
            slots.append("artifact-1")
        return Outcome(True, tuple(slots))

    def _read_urd(self, cmd: RunCommand) -> Document:
        f = cmd.file("urd")
        if f is None:
            raise AgentError(
                "input_invalid",
                "INPUT-001",
                "read",
                "Thiếu tài liệu URD",
                user_action=replace_urd(
                    "Tải tài liệu URD", "Tải tệp URD (.docx hoặc .md) rồi chạy lại"
                ),
            )
        doc = Document.parse(self.objects.get(f["ref"]), f.get("format", "md"))
        doc.ensure_reviewable()
        return doc

    def _template(self, cmd: RunCommand) -> Template:
        f = cmd.file("bieu-mau")
        if f is None:
            return self.template
        return self.template.from_upload(
            Document.parse(self.objects.get(f["ref"]), f.get("format", "md")),
            f.get("name", ""),
        )

    def _fail(self, cmd: RunCommand, e: AgentError) -> Outcome:
        error = e.to_dict()
        if cmd.error_url:
            try:
                self._put_json(cmd.error_url, error)
            # bắt mọi lỗi có chủ đích: không ghi được error.json vẫn báo FAILED
            except Exception as x:
                log.warning("không ghi được error.json: %s", type(x).__name__)
        return Outcome(False, error=error)

    def _put_json(self, url: str, obj: Any) -> None:
        self.objects.put(
            url, json.dumps(obj, ensure_ascii=False).encode(), "application/json"
        )


# ── bước AI (uỷ quyền chấm cho LLM qua gateway, parse câu trả lời vào kết quả) ────────
class AiStep:
    """toan-van: một lời gọi — toàn văn đã che + mọi tiêu chí → AI trả mảng kết luận,
    agent parse và gộp (merge_ai).
    theo-muc (hoặc dự phòng khi tài liệu quá cỡ / câu trả lời hỏng): mỗi mục có nội dung
    một lời gọi.
    Hết trần chi phí / gateway không trả lời → dừng, giữ kết luận luật. DLP chặn →
    masking_failed; mất phiên → lỗi thử lại được (nền tảng mở lại phiên)."""

    def __init__(
        self,
        llm: Llm | None,
        doc: Document,
        template: Template,
        mask: Masker,
        limits: AiLimits,
    ):
        self.llm, self.doc, self.template, self.mask, self.limits = (
            llm,
            doc,
            template,
            mask,
            limits,
        )
        self.usage, self.stopped, self.done, self.last_error = (
            Usage(),
            "",
            False,
            "",
        )
        self.notes: list[str] = []
        self.report: Callable[[dict[str, Any]], None] | None = (
            None  # sau mỗi lần gọi: gửi usage cộng dồn
        )

    @property
    def active(self) -> bool:
        return self.llm is not None and not self.stopped

    @property
    def summary(self) -> str:
        if self.llm is None:
            return "không dùng AI (lệnh không có execution / directLlm)"
        how = (
            "qua gateway" if self.llm.via == "gateway" else "gọi trực tiếp nhà cung cấp"
        )
        used = (
            f"AI {how} ({self.llm.model}, {self.usage.calls} lượt, "
            f"{self.usage.input_tokens}/"
            f"{self.usage.output_tokens} token vào/ra, "
            f"cache {self.usage.cache_read} đọc / "
            f"{self.usage.cache_creation} ghi)"
        )
        return "; ".join(
            [used, *self.notes]
            + ([f"AI dừng giữa chừng: {self.stopped}"] if self.stopped else [])
        )

    def review_document(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        question = ai_document_question(self.doc, self.template, self.mask)
        cap = self.limits.max_input_chars
        if cap and len(question) > cap:
            self.notes.append(
                f"tài liệu {len(question)} ký tự > trần {cap}: hỏi theo mục"
            )
            return items
        raw = self._ask(AI_DOC_SYSTEM, question, AI_DOC_SCHEMA)
        answers = raw.get("items") if isinstance(raw, dict) else None
        if not isinstance(answers, list):
            if not self.stopped:
                self.notes.append(
                    f"toàn văn ({len(question)} ký tự): "
                    f"{self.last_error or 'câu trả lời hỏng'} — hỏi theo mục"
                )
            return items
        self.notes.append(
            f"toàn văn {len(question)} ký tự, {len(answers)} tiêu chí trong một lần gọi"
        )
        self.done = True
        by_code = {
            op.code: op
            for op in (AiOpinion.parse(a, self._model) for a in answers)
            if op
        }
        return [
            self._merge(item, sec, by_code.get(sec.code))
            for item, sec in zip(items, self.template.sections)
        ]

    def review_sections(
        self,
        items: list[dict[str, Any]],
        progress: Progress,
        canceled: Callable[[], bool],
    ) -> list[dict[str, Any]] | None:
        out = []
        for n, (item, sec) in enumerate(zip(items, self.template.sections), 1):
            if canceled():
                return None
            body = section_body(sec, self.doc)
            if not (self.active and body):
                out.append(item)  # không có nội dung để AI đọc → giữ kết luận luật
                continue
            progress("scoring_progress", f"AI chấm mục {sec.title}", n, len(items))
            raw = self._ask(
                AI_SECTION_SYSTEM,
                ai_section_question(sec, body, self.mask),
                AI_SECTION_SCHEMA,
            )
            out.append(
                self._merge(
                    item,
                    sec,
                    (
                        AiOpinion.parse({**raw, "code": sec.code}, self._model)
                        if isinstance(raw, dict)
                        else None
                    ),
                )
            )
        self.done = True
        return out

    @property
    def _model(self) -> str:
        return self.llm.model if self.llm else ""

    def _merge(
        self, item: dict[str, Any], sec: Section, op: AiOpinion | None
    ) -> dict[str, Any]:
        if op is None:
            return {
                **item,
                "opinions": two_opinions(
                    item["opinions"],
                    "AI không trả lời tiêu chí này: giữ kết luận của luật",
                ),
            }
        return merge_ai(item, sec, op, self.doc, self.mask, self.template)

    def _ask(self, system: str, user: str, schema: dict[str, Any]) -> Any:
        assert self.llm is not None
        cap = self.limits.max_input_chars
        if cap and len(user) > cap:
            self.last_error = f"vượt trần {cap} ký tự"
            return None
        try:
            raw, used = self.llm.ask(
                system, user, schema, self.limits.max_output_tokens
            )
        except LlmError as e:
            if e.used:
                self.usage.add(e.used)
                self._report()
            if e.kind == "dlp":
                raise AgentError(
                    "masking_failed",
                    "MASK-001",
                    "score",
                    "Gateway chặn: nội dung gửi AI còn thuật ngữ cấm",
                ) from None
            if e.kind == "lost_session":
                raise AgentError(
                    "internal",
                    "AGT-001",
                    "score",
                    "Mất phiên LLM của lượt chạy",
                    retryable=True,
                ) from None
            if e.kind == "auth":  # directLlm: nhà cung cấp từ chối khoá
                raise bad_ai_key(
                    "Nhà cung cấp AI từ chối khoá của kết nối AI — "
                    "kiểm tra lại kết nối AI"
                ) from None
            self.last_error = (
                "vượt ngữ cảnh của model" if e.kind == "too_large" else str(e)
            )
            if e.kind not in (
                "bad_answer",
                "too_large",
            ):  # hỏng / quá cỡ một lần → vẫn thử theo mục
                self.stopped = e.code
            return None
        self.usage.add(used)
        self._report()
        return raw

    def _report(self) -> None:
        if self.report:
            self.report(self.usage.to_dict())
