"""Chạy một lượt A2A cho một agent skillops (phần FINAL, H4 của docs/chuan-hoa-a2a.md).

Agent chỉ hiện thực `review(ctx) -> ReviewResult`. `TaskExecutor.run(agent, task)`
lo phần còn lại, theo khuôn `ReviewUrd.execute` của agent mẫu:

- thư mục tạm riêng cho lượt, luôn xoá khi xong (kể cả lỗi / huỷ);
- tải tệp (`ctx.file(key)`) và kho mã (`ctx.repos`) khi agent cần, trần cỡ theo card;
- LLM của lượt (`ctx.llm`) dựng khi agent cần, từ `directLlm` của lệnh;
- huỷ: `ctx.check()` ném `Canceled`, lượt dừng, không ghi kết quả (đã báo
  CANCELED); đã gọi AI thì ghi error.json mang usage;
- `AgentError` -> error.json + FAILED; lỗi lạ -> `internal` (không lộ chi tiết);
- điền các trường bắt buộc của `ItemResult`, kiểm `ResultDocument` theo schema rồi
  PUT khe `result` và các khe `artifact-*`.
"""

from __future__ import annotations

import hashlib
import json
import re
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from skillops.a2a.card import AgentCard
from skillops.a2a.command import RunCommand
from skillops.a2a.core import Outcome, Task
from skillops.a2a.errors import (
    AgentError,
    bad_ai_key,
    input_invalid,
    internal,
    invalid_command,
)
from skillops.a2a.io import GitRepoFetcher, PresignedObjectIO, remove_tree
from skillops.a2a.schema import ContractSchema
from skillops.a2a.usage import Usage
from skillops.utils import LogManager

log = LogManager().get_logger(__name__)

# hạng căn cứ -> độ tin cậy (agent mẫu: hợp đồng A2A v1, V1.4 R13; agent không tự cho)
CONFIDENCE = {"A": 0.95, "B": 0.85, "C": 0.5}
DEFAULT_CONFIDENCE = 0.5
HEX64 = re.compile(r"^[0-9a-f]{64}$")
SAFE_NAME = re.compile(r"[^A-Za-z0-9_.-]")
MASKS = (
    ("EMAIL", re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")),
    ("PHONE", re.compile(r"(?<!\d)(?:\+?84|0)\d{9,10}(?!\d)")),
)


class Canceled(Exception):
    """Nền tảng đã huỷ lượt: dừng ngay, không ghi đầu ra."""


@dataclass(frozen=True)
class Artifact:
    """Một khe đầu ra phụ (`artifact-*`): nội dung + media type."""

    data: bytes
    media: str = "text/markdown"

    @classmethod
    def text(cls, content: str, media: str = "text/markdown") -> Artifact:
        """Artifact từ chuỗi (UTF-8)."""
        return cls(content.encode("utf-8"), media)


@dataclass
class ReviewResult:
    """Kết quả agent trả: items (ItemResult), findings, artifacts theo tên khe."""

    items: list[dict[str, Any]]
    findings: list[dict[str, Any]] = field(default_factory=list)
    artifacts: dict[str, Artifact] = field(default_factory=dict)

    @classmethod
    def parse(cls, value: Any) -> ReviewResult:
        """Từ câu trả lời JSON `{"items": [...], "findings": [...]}` của agent
        (dict hoặc chuỗi JSON); không có `items` dạng mảng -> internal."""
        data = value
        if isinstance(value, str):
            try:
                data = json.loads(value)
            except ValueError:
                data = None
        items = data.get("items") if isinstance(data, dict) else None
        if not isinstance(items, list) or not items:
            raise internal("Agent không trả danh sách kết luận (items)")
        findings = data.get("findings") if isinstance(data, dict) else None
        return cls(list(items), list(findings or []))


@dataclass(frozen=True)
class BuildInfo:
    """Bản build đang chạy: để truy vết trong kết quả (H8)."""

    skill: str
    version: int | None = None
    digest: str = ""

    @property
    def prompt_version(self) -> str:
        """`<skill>@<version MLflow>` (tối đa 64 ký tự)."""
        ref = self.version if self.version is not None else "local"
        return f"{self.skill}@{ref}"[:64]

    @property
    def prompt_hash(self) -> str:
        """Digest dạng 64 hex (băm lại nếu digest của registry có dạng khác)."""
        if HEX64.match(self.digest):
            return self.digest
        return hashlib.sha256(self.digest.encode()).hexdigest()


class Masker:
    """Che dữ liệu cá nhân theo `declaration.masking.kinds` (EMAIL, PHONE)."""

    def __init__(self, kinds: tuple[str, ...] = ("EMAIL", "PHONE")) -> None:
        """kinds: loại dữ liệu phải che."""
        self.rules = [(k, rx) for k, rx in MASKS if k in kinds]
        self.total = 0

    def __call__(self, text: str) -> str:
        """Văn bản đã che (`[EMAIL]`, `[PHONE]`); đếm số chỗ đã che."""
        for kind, rx in self.rules:
            text, n = rx.subn(f"[{kind}]", text)
            self.total += n
        return text


LlmFactory = Callable[["RunContext"], Any]


class RunContext:
    """Những gì agent dùng trong một lượt; tải tệp / kho / LLM khi được hỏi tới."""

    def __init__(self, task: Task, env: RunEnv, skill_dir: Path, work: Path) -> None:
        """task: task A2A; env: hạ tầng của executor; work: thư mục tạm của lượt."""
        self.task = task
        self.env = env
        self.skill_dir = skill_dir
        self.work = work
        self.usage = Usage()
        masking = env.card.declaration.get("masking") or {}
        self.mask = Masker(tuple(masking.get("kinds") or ("EMAIL", "PHONE")))
        self._files: dict[str, list[Path]] = {}
        self._repos: list[Path] | None = None
        # mẫu đường dẫn (kiểu gitignore, vd "*.java") agent cần trong kho; đặt trước
        # khi đọc `repos` thì clone chỉ tải các tệp đó (partial + sparse checkout) và
        # kiểm trần dung lượng. Rỗng: lấy cả kho như cũ.
        self.repo_paths: tuple[str, ...] = ()
        self._llm: Any = None

    # ---------- đầu vào ----------
    @property
    def cmd(self) -> RunCommand:
        """Lệnh ar.run.v1 của task."""
        return self.task.cmd

    @property
    def options(self) -> dict[str, Any]:
        """Tuỳ chọn của lệnh, bù mặc định theo `declaration.options` của card."""
        defaults = {
            str(o["key"]): o.get("default")
            for o in self.env.card.declaration.get("options") or []
            if "default" in o
        }
        return {**defaults, **self.cmd.options}

    def files(self, key: str) -> list[Path]:
        """Mọi tệp của ô `key`, đã tải về và kiểm sha256 + cỡ (trần `maxMb`)."""
        if key not in self._files:
            paths = []
            for n, f in enumerate(self.cmd.files(key), 1):
                name = SAFE_NAME.sub("_", str(f.get("name") or f"tep-{n}"))
                dest = self.work / "inputs" / key / f"{n}-{name}"
                self.env.objects.download(f["ref"], dest, self.env.card.max_bytes(key))
                paths.append(dest)
            self._files[key] = paths
        return self._files[key]

    def file(self, key: str, required: bool = False) -> Path | None:
        """Tệp đầu tiên của ô `key`; required mà thiếu -> INPUT-001."""
        paths = self.files(key)
        if paths:
            return paths[0]
        if required:
            raise input_invalid("INPUT-001", f"Thiếu tệp ở ô {key}")
        return None

    def file_format(self, key: str) -> str:
        """`format` nền tảng gắn cho tệp đầu tiên của ô `key` ("" nếu không có)."""
        f = self.cmd.file(key)
        return str((f or {}).get("format") or "")

    @property
    def repos(self) -> list[Path]:
        """Các kho mã đã lấy về đúng commit (báo tiến độ "Lấy kho: ...")."""
        if self._repos is None:
            key = self.env.card.repo_input_key or "code"
            limit = self.env.card.max_bytes(key)
            self._repos = []
            for repo in self.cmd.repositories:
                self.check()
                path = self.env.repo_fetcher.fetch(
                    repo, self.work / "repos", limit, paths=self.repo_paths
                )
                self._repos.append(path)
                label = GitRepoFetcher.label(repo)
                self.progress("read_completed", f"Lấy kho: {label} thành công")
        return self._repos

    # ---------- LLM ----------
    @property
    def llm(self) -> Any:
        """Chat model LangChain của lượt (từ directLlm); AgentError nếu không dựng
        được (thiếu kết nối AI, phong bì sai, model ngoài danh sách)."""
        if self._llm is None:
            if self.env.llm_factory is None:
                raise internal("Agent chưa được cấu hình để gọi LLM")
            self._llm = self.env.llm_factory(self)
        return self._llm

    @property
    def model_name(self) -> str:
        """Model của lượt: model cố định của deployment (a2a.llm: agent) nếu có, không
        thì directLlm.model; "" nếu không có cả hai."""
        return self.env.model_name or str(self.cmd.direct_llm.get("model") or "")

    # ---------- tiến độ / huỷ ----------
    def progress(
        self,
        milestone: str,
        label: str,
        done: int | None = None,
        total: int | None = None,
    ) -> None:
        """Callback đang chạy, kèm usage cộng dồn nếu đã gọi LLM."""
        usage = None if self.usage.empty else self.usage.to_dict()
        self.task.progress(milestone, label, done, total, usage=usage)

    def report_usage(self) -> None:
        """Gửi usage cộng dồn trong một callback đang chạy (sau mỗi lần gọi LLM)."""
        if not self.usage.empty:
            self.task.progress(
                "scoring_progress",
                f"Đã gọi AI {self.usage.calls + self.usage.failed} lần",
                usage=self.usage.to_dict(),
            )

    def canceled(self) -> bool:
        """Nền tảng đã huỷ lượt."""
        return self.task.canceled

    def check(self) -> None:
        """Ném Canceled nếu đã bị huỷ (gọi giữa các bước dài)."""
        if self.task.canceled:
            raise Canceled()


class ReviewAgent(Protocol):
    """Agent chạy được một lượt A2A."""

    def review(self, ctx: RunContext) -> ReviewResult:
        """Chấm một lượt."""


@dataclass
class RunEnv:
    """Hạ tầng dùng chung cho mọi lượt của một deployment."""

    card: AgentCard
    build: BuildInfo
    objects: PresignedObjectIO = field(default_factory=PresignedObjectIO)
    fetcher: GitRepoFetcher | None = None
    llm_factory: LlmFactory | None = None
    # lỗi "nhà cung cấp từ chối khoá" -> AGT-003 (skillops.a2a.llm.AUTH_ERRORS)
    auth_errors: tuple[type[BaseException], ...] = ()
    # model cố định của mọi lượt (a2a.llm: agent); "" = theo directLlm của lệnh
    model_name: str = ""
    # không gian tạm riêng của tiến trình (skillops/a2a/workspace.py, tuỳ chọn);
    # None: thư mục của lượt là mkdtemp trong $TMPDIR như cũ
    workspace: Any = None

    @property
    def repo_fetcher(self) -> GitRepoFetcher:
        """fetcher, mặc định dùng chung kênh tải `objects`."""
        if self.fetcher is None:
            self.fetcher = GitRepoFetcher(self.objects)
        return self.fetcher


class ResultBuilder:
    """Điền trường bắt buộc của ItemResult, dựng và kiểm ResultDocument."""

    def __init__(self, env: RunEnv) -> None:
        """env: card + build của deployment."""
        self.env = env
        props = ContractSchema().bundle["$defs"]["ItemResult"]["properties"]
        self.item_fields = frozenset(props)

    def item(self, raw: dict[str, Any], model: str) -> dict[str, Any]:
        """ItemResult đủ trường; khoá lạ bị bỏ (schema cấm), thiếu mã / kết luận
        -> internal."""
        if not raw.get("criterionCode") or not raw.get("verdict"):
            raise internal("Agent trả kết luận thiếu criterionCode hoặc verdict")
        if dropped := sorted(set(raw) - self.item_fields):
            log.warning(
                "a2a.result.fields_dropped",
                "Bỏ trường không có trong ItemResult",
                criterion=raw.get("criterionCode"),
                fields=dropped,
            )
        item = {k: v for k, v in raw.items() if k in self.item_fields}
        grade = item.get("evidenceGrade")
        build = self.env.build
        item.setdefault("source", "ai")
        item.setdefault("evidence", [])
        item.setdefault("reason", "")
        item.setdefault("redLight", False)
        item.setdefault("confidence", CONFIDENCE.get(str(grade), DEFAULT_CONFIDENCE))
        item.setdefault("criteriaSetVersion", build.prompt_version)
        if model:
            item.setdefault("model", model[:200])
        item["agentVersion"] = self.env.card.version
        item["promptVersion"] = build.prompt_version
        item["promptHash"] = build.prompt_hash
        return item

    def document(
        self, cmd: RunCommand, result: ReviewResult, usage: Usage, model: str
    ) -> dict[str, Any]:
        """ResultDocument đã kiểm schema; sai -> internal (kèm lỗi schema trong log)."""
        corr = cmd.correlation
        doc: dict[str, Any] = {
            "jobId": str(corr.get("jobId") or ""),
            "commandId": cmd.command_id,
            "mode": str(corr.get("mode") or "review"),
            "items": [self.item(i, model) for i in result.items],
            "usage": usage.to_dict(),
        }
        if result.findings:
            doc["findings"] = result.findings
        if errs := ContractSchema().errors("ResultDocument", doc):
            log.error("a2a.result.invalid", "Kết quả sai hợp đồng", errors=errs)
            raise internal("Kết quả của agent sai hợp đồng ResultDocument")
        return doc


class TaskExecutor:
    """Chạy trọn một lượt cho một agent: runner của A2ACore."""

    def __init__(self, env: RunEnv, skill_dir: Path) -> None:
        """env: hạ tầng của deployment; skill_dir: thư mục skill của bản build."""
        self.env = env
        self.skill_dir = skill_dir
        self.results = ResultBuilder(env)

    def run(self, agent: ReviewAgent, task: Task) -> Outcome | None:
        """Outcome (đã ghi đầu ra / error.json); None nếu bị huỷ giữa chừng.

        Lỗi lạ (không phải AgentError): ghi error.json `internal` rồi ném tiếp.
        """
        if self.env.workspace is not None:
            work = self.env.workspace.new_run()
        else:
            work = Path(tempfile.mkdtemp(prefix="skillops-run-"))
        ctx = RunContext(task, self.env, self.skill_dir, work)
        try:
            ctx.progress("read_started", "Bắt đầu lượt chạy")
            result = agent.review(ctx)
            ctx.check()
            return self._write(ctx, result)
        except Canceled:
            log.info("a2a.task.stopped", "Dừng vì nền tảng huỷ", task_id=task.id)
            if not ctx.usage.empty:
                # hợp đồng A4: huỷ sau khi đã gọi AI thì error.json mang usage
                self._fail(ctx, internal("Run canceled by the platform"))
            return None
        except AgentError as e:
            return self._fail(ctx, e)
        except self.env.auth_errors as e:
            log.warning(
                "a2a.llm.auth_failed",
                "Nhà cung cấp AI từ chối khoá của kết nối",
                error_type=type(e).__name__,
            )
            return self._fail(ctx, bad_ai_key("Nhà cung cấp AI từ chối khoá API"))
        except Exception as e:
            # lỗi lạ: ghi error.json (internal, không lộ chi tiết) rồi ném tiếp;
            # A2ACore báo FAILED cho nền tảng, luồng ghi traceback
            self._fail(ctx, internal(f"Lỗi nội bộ của agent: {type(e).__name__}"))
            raise
        finally:
            remove_tree(work)

    def _write(self, ctx: RunContext, result: ReviewResult) -> Outcome:
        """PUT khe result và các artifact có khe trong lệnh."""
        url = ctx.cmd.slot_url("result")
        if url is None:
            raise invalid_command("Lệnh thiếu khe result")
        doc = self.results.document(ctx.cmd, result, ctx.usage, ctx.model_name)
        self._put_json(url, doc)
        slots = ["result"]
        for name, art in result.artifacts.items():
            if slot := ctx.cmd.slot_url(name):
                self.env.objects.put(slot, art.data, art.media)
                slots.append(name)
            else:
                log.warning("a2a.slot.missing", "Lệnh không cấp khe", slot=name)
        return Outcome(True, tuple(slots))

    def _fail(self, ctx: RunContext, err: AgentError) -> Outcome:
        """Ghi error.json (kèm usage đã tốn) và trả Outcome lỗi."""
        if err.usage is None and not ctx.usage.empty:
            err.usage = ctx.usage
        doc = err.to_document()
        log.warning(
            "a2a.task.error",
            "Lượt chạy lỗi",
            task_id=ctx.task.id,
            error_code=doc.get("errorCode"),
            message_code=doc.get("messageCode"),
            detail=str(doc.get("detail") or "")[:500],
        )
        if ctx.cmd.error_url:
            try:
                self._put_json(ctx.cmd.error_url, doc)
            except AgentError:
                log.warning("a2a.error_json.failed", "Không ghi được error.json")
        return Outcome(False, error=doc)

    def _put_json(self, url: str, doc: dict[str, Any]) -> None:
        """PUT một tài liệu JSON."""
        body = json.dumps(doc, ensure_ascii=False).encode("utf-8")
        self.env.objects.put(url, body, "application/json")


ANSWER_FORMAT = (
    "Trả lời DUY NHẤT một JSON object: "
    '{"items": [...], "findings": [...]}. Mỗi phần tử items là kết luận cho một '
    "tiêu chí: criterionCode, verdict (pass | fail | na | needs_human | "
    "not_evaluated | not_reviewed), reason, evidence [{location, quote, "
    "citationValid}] (bắt buộc ≥ 1 khi pass / fail; quote đã che dữ liệu cá nhân), "
    "evidenceGrade (A | B | C), fixSuggestion (bắt buộc khi fail), opinions (tối đa "
    "2, bắt buộc khi needs_human), missingInputs (bắt buộc khi not_reviewed)."
)


def task_prompt(ctx: RunContext, base: Path) -> str:
    """Mô tả lượt cho agent: đầu vào (đã tải), kho mã, tuỳ chọn, khuôn trả lời.

    base: gốc đường dẫn hiển thị: ctx.work (đường dẫn thật) hoặc Path("/") (đường
    dẫn ảo trong sandbox của deepagent, gốc là ctx.work).
    """
    lines = ["Lượt thẩm định (lệnh ar.run.v1). Đầu vào:"]
    for key in ctx.cmd.input_keys:
        label = ctx.env.card.input_spec(key).get("label") or key
        for path in ctx.files(key):
            shown = base / path.relative_to(ctx.work)
            lines.append(f"- {key} ({label}, {ctx.file_format(key)}): {shown}")
    for repo, path in zip(ctx.cmd.repositories, ctx.repos):
        shown = base / path.relative_to(ctx.work)
        lines.append(f"- kho mã {GitRepoFetcher.label(repo)}: {shown}")
    lines.append(f"Tuỳ chọn: {json.dumps(ctx.options, ensure_ascii=False)}")
    lines.append(ANSWER_FORMAT)
    return "\n".join(lines)
