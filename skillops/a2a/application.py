"""Use case "Phân loại văn bản đến" trên một lệnh `ar.run.v1` (hợp đồng agent-a2a/v1 1.8.0).

Luồng: đọc văn bản (E1) → chặn văn bản mật → dựng model của lượt (B5, directLlm) → mỗi văn bản: che dữ liệu, chạy skill
bằng deepagents, kiểm từ khoá, báo tiến độ + usage cộng dồn (P3) → ghi `result` + `artifact-1` (E2). Lỗi → `error.json`
kèm usage. Chỉ nói chuyện qua cổng (ObjectIO, ModelFactory, Progress); không biết HTTP hay A2A.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from skillops.a2a.domain import (
    INPUT_KEY,
    OPTION_KEY,
    AgentError,
    Doc,
    ItemContext,
    internal,
    not_evaluated_item,
    not_reviewed_item,
    provider_not_allowed,
    provider_unavailable,
    render_report,
    result_document,
    secret_document,
    to_item,
)
from skillops.a2a.reader import to_text
from skillops.agent import SkillAgent
from skillops.masking import Masker, secret_mark
from skillops.usage import UsageCollector
from skillops.utils import get_logger

log = get_logger(__name__)

RESULT_MAX_BYTES = 4194304
REPORT_MAX_BYTES = 1048576


# ── cổng ─────────────────────────────────────────────────────────────────────────────────────────────────────────────
class ObjectIO(Protocol):
    def get(self, ref: dict[str, Any], max_bytes: int | None = None) -> bytes: ...

    def put(self, url: str, data: bytes, media: str, max_bytes: int | None = None) -> None: ...


class ModelFactory(Protocol):
    def for_task(self, cmd: RunCommand) -> Any: ...  # → TaskModel(chat, name, provider); lỗi → AgentError

    def classify(self, error: BaseException) -> tuple[str, float | None]: ...


class Progress(Protocol):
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


# ── lệnh ─────────────────────────────────────────────────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class RunCommand:
    """Phần của ar.run.v1 (`$defs/RunCommand`) mà use case cần."""

    raw: dict[str, Any]

    def files(self, key: str) -> list[dict[str, Any]]:
        return [f for i in self.raw.get("inputs") or [] if i.get("key") == key for f in i.get("files") or []]

    def slot(self, name: str) -> dict[str, Any] | None:
        return next((s for s in (self.raw.get("output") or {}).get("slots") or [] if s.get("name") == name), None)

    @property
    def correlation(self) -> dict[str, Any]:
        return self.raw.get("correlation") or {}

    @property
    def limits(self) -> dict[str, Any]:
        return self.raw.get("limits") or {}

    @property
    def deadline(self) -> datetime | None:
        try:
            d = datetime.fromisoformat(str(self.limits.get("deadline")).replace("Z", "+00:00"))
        except ValueError:
            return None
        return d if d.tzinfo else d.replace(tzinfo=UTC)

    @property
    def cost_cap(self) -> float | None:
        cap = self.limits.get("costCapUsd")
        return float(cap) if cap else None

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
        """Phong bì khoá AI phải đúng lượt này (DirectCredentialPayload)."""
        return {
            "commandId": str(self.correlation.get("commandId") or ""),
            "agentCode": str(self.raw.get("agentCode") or ""),
            "agentVersion": str(self.raw.get("agentVersion") or ""),
        }

    @property
    def error_slot(self) -> dict[str, Any]:
        return self.raw.get("errorOutput") or {}


# ── skill đóng sẵn trong image ───────────────────────────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class SkillBundle:
    """Skill do `pipeline.py package` kéo từ MLflow Skill Registry vào agent/build/ (kèm skill.lock.json)."""

    dir: Path
    name: str
    registry_version: int
    skill_version: str
    digest: str
    agent_version: str
    units: tuple[str, ...] = ()
    default_unit: str = ""

    @property
    def uri(self) -> str:
        return f"skills:/{self.name}/{self.registry_version}"

    @classmethod
    def load(cls, build_dir: Path) -> SkillBundle:
        lock = json.loads((build_dir / "skill.lock.json").read_text(encoding="utf-8"))
        skill_dir = build_dir / "skill" / lock["name"]
        table = skill_dir / "assets" / "bang-dinh-tuyen.json"
        units: tuple[str, ...] = ()
        default = ""
        if table.is_file():  # skill có bảng định tuyến → agent kiểm đơn vị AI trả có nằm trong bảng
            t = json.loads(table.read_text(encoding="utf-8"))
            default = str(t.get("mac_dinh") or "")
            units = tuple(
                dict.fromkeys([*(str(u["ten"]) for u in t.get("don_vi") or []), *([default] if default else [])])
            )
        return cls(
            dir=skill_dir,
            name=lock["name"],
            registry_version=int(lock["registryVersion"]),
            skill_version=str(lock.get("skillVersion") or ""),
            digest=str(lock.get("digest") or ""),
            agent_version=str(lock["agentVersion"]),
            units=units,
            default_unit=default,
        )

    def context(self) -> ItemContext:
        return ItemContext(
            agent_version=self.agent_version,
            criteria_set_version=str(self.registry_version),
            prompt_version=self.skill_version,
            prompt_hash=self.digest,
            units=self.units,
            default_unit=self.default_unit,
        )


# ── use case ─────────────────────────────────────────────────────────────────────────────────────────────────────────
def _utcnow() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class Tuning:
    """Giới hạn agent tự giữ khi gọi thẳng nhà cung cấp (cách direct không có gateway chặn hộ)."""

    max_input_mb: float = 10  # = declaration.inputs[van-ban].maxMb
    max_input_chars: int = 8000  # số ký tự đầu mỗi văn bản gửi AI
    max_steps: int = 50  # trần số bước graph deepagents mỗi văn bản
    retries: int = 2  # số lần thử lại khi nhà cung cấp lỗi tạm thời
    deadline_margin_s: float = 60  # dừng hỏi AI khi còn ít hơn chừng này tới limits.deadline
    prices: dict[str, dict[str, float]] = field(default_factory=dict)  # USD / triệu token, để giữ costCapUsd
    sleep: Callable[[float], None] = time.sleep
    now: Callable[[], datetime] = _utcnow

    @property
    def max_input_bytes(self) -> int:
        return int(self.max_input_mb * (1 << 20))


class ClassifyDocs:
    """Chạy trọn một lệnh. `execute` trả Outcome (đã ghi đầu ra / error.json), None nếu bị huỷ giữa chừng."""

    def __init__(self, objects: ObjectIO, models: ModelFactory, skill: SkillBundle, tuning: Tuning | None = None):
        self.objects, self.models, self.skill = objects, models, skill
        self.tuning = tuning or Tuning()

    def execute(self, cmd: RunCommand, progress: Progress, canceled: Callable[[], bool]) -> Outcome | None:
        corr = cmd.correlation
        log.info("run.start", "Nhận lượt chạy", command_id=corr.get("commandId"), attempt=corr.get("attempt"))
        try:
            outcome = self._run(cmd, progress, canceled)
        except AgentError as e:
            return self._fail(cmd, e)
        except Exception as e:  # pylint: disable=broad-exception-caught  # lỗi lạ: báo internal, không lộ chi tiết
            log.error("run.crashed", "Lỗi nội bộ của agent", error=type(e).__name__)
            return self._fail(cmd, internal(f"agent internal error: {type(e).__name__}", retryable=True))
        if outcome is None:
            log.info("run.canceled", "Lượt chạy bị huỷ", command_id=corr.get("commandId"))
        return outcome

    # ---------- các bước ----------
    def _run(self, cmd: RunCommand, progress: Progress, canceled: Callable[[], bool]) -> Outcome | None:
        progress("read_started", "Đọc văn bản đến")
        docs = self._read(cmd)
        ctx = self.skill.context()
        if not docs:  # khe van-ban khai recommended: thiếu → Chưa xét, không phải lỗi; không gọi AI
            return self._write(
                cmd, [not_reviewed_item(ctx)], docs, usage=UsageCollector(model=""), masker=Masker(), model=""
            )
        if any(secret_mark(d.text) for d in docs):
            raise secret_document()
        progress("read_completed", f"Đã đọc {len(docs)} văn bản")

        task_model = self.models.for_task(cmd)
        usage = UsageCollector(
            model=task_model.name, provider=task_model.provider, via="direct", prices=self.tuning.prices
        )
        if cmd.cost_cap and not usage.priced:
            log.warning("run.cost_cap.unpriced", "Không có bảng giá cho model, không giữ được costCapUsd")
        masker, items = Masker(), []
        progress("scoring_started", "Bắt đầu phân loại")
        try:
            with SkillAgent(
                self.skill.dir, task_model.chat, [usage], log_content=False, max_steps=self.tuning.max_steps
            ) as agent:
                for i, doc in enumerate(docs, 1):
                    if canceled():
                        return None
                    if stop := self._stop_reason(cmd, usage):
                        items.append(not_evaluated_item(i, ctx, task_model.name, stop))
                        continue
                    masked = masker(doc.text[: self.tuning.max_input_chars])
                    out = self._invoke(agent, masked, canceled)
                    if out is None:
                        return None
                    items.append(to_item(i, doc, masked, out, ctx=ctx, model=task_model.name))
                    progress("scoring_progress", f"Phân loại văn bản {i}/{len(docs)}", i, len(docs), usage.snapshot())
        except AgentError as e:
            e.usage = usage.snapshot()
            raise
        except Exception as e:  # pylint: disable=broad-exception-caught
            log.error("run.crashed", "Lỗi khi chạy skill", error=type(e).__name__)
            err = internal(f"skill run failed: {type(e).__name__}", retryable=True)
            err.usage = usage.snapshot()
            raise err from None
        return self._write(cmd, items, docs, usage=usage, masker=masker, model=task_model.name)

    def _read(self, cmd: RunCommand) -> list[Doc]:
        docs = []
        trich = cmd.options.get(OPTION_KEY)
        if isinstance(trich, str) and trich.strip():
            docs.append(Doc(ref=OPTION_KEY, label="Trích yếu nhập tay", text=trich.strip()))
        for n, f in enumerate(cmd.files(INPUT_KEY), 1):
            data = self.objects.get(f["ref"], self.tuning.max_input_bytes)
            docs.append(Doc(ref=str(f.get("fileId") or f"VB-{n}"), label=f"Tệp {n}", text=to_text(data)))
        return docs

    def _stop_reason(self, cmd: RunCommand, usage: UsageCollector) -> str:
        """Agent tự giữ limits.deadline và limits.costCapUsd (cách 2 không có gateway chặn hộ)."""
        deadline = cmd.deadline
        if deadline and (deadline - self.tuning.now()).total_seconds() < self.tuning.deadline_margin_s:
            return "Chưa đánh giá: lượt chạy sắp chạm hạn chót, agent dừng hỏi AI để kịp ghi kết quả."
        cap = cmd.cost_cap
        if cap and usage.priced and usage.cost_usd >= cap:
            return f"Chưa đánh giá: đã chạm trần chi phí của lượt ({cap} USD), agent dừng hỏi AI."
        return ""

    def _invoke(self, agent: SkillAgent, text: str, canceled: Callable[[], bool]) -> dict[str, Any] | None:
        """Chạy skill trên một văn bản; lỗi tạm thời của nhà cung cấp → chờ theo retry-after rồi thử lại."""
        for attempt in range(self.tuning.retries + 1):
            try:
                return agent.invoke(text)
            except Exception as e:  # pylint: disable=broad-exception-caught
                if type(e).__name__ == "GraphRecursionError":  # AI gọi tool quá số bước cho phép
                    return {"don_vi": None, "ly_do": "", "valid_json": False}
                kind, wait = self.models.classify(e)
                if kind == "auth":
                    raise provider_not_allowed() from None
                if kind != "transient":
                    raise
                if attempt == self.tuning.retries:
                    raise provider_unavailable("AI provider is unavailable after retries") from None
                if canceled():
                    return None
                log.warning("run.ai.retry", "Nhà cung cấp AI lỗi tạm thời, thử lại", attempt=attempt + 1)
                self.tuning.sleep(min(wait if wait is not None else 2.0**attempt, 30.0))
        return None

    def _write(
        self,
        cmd: RunCommand,
        items: list[dict[str, Any]],
        docs: list[Doc],
        *,
        usage: UsageCollector,
        masker: Masker,
        model: str,
    ) -> Outcome:
        """E2: result (bắt buộc) rồi artifact-1 (nếu nền tảng cấp khe). Callback final do lớp giao thức gửi sau."""
        result = cmd.slot("result")
        if result is None:
            raise internal("command has no result slot")
        doc = result_document(cmd.correlation, items, usage.snapshot())
        self.objects.put(
            result["url"],
            json.dumps(doc, ensure_ascii=False).encode(),
            "application/json",
            min(int(result.get("maxBytes") or RESULT_MAX_BYTES), RESULT_MAX_BYTES),
        )
        slots = ["result"]
        report = cmd.slot("artifact-1")
        if report:
            text = render_report(
                items,
                docs,
                self.skill.context(),
                skill=self.skill.uri,
                model=model,
                masked=masker.total,
                max_input_chars=self.tuning.max_input_chars,
            )
            limit = min(int(report.get("maxBytes") or REPORT_MAX_BYTES), REPORT_MAX_BYTES)
            body = text.encode()[:limit].decode("utf-8", "ignore").encode()  # cắt theo trần, không vỡ ký tự UTF-8
            self.objects.put(report["url"], body, "text/markdown", limit)
            slots.append("artifact-1")
        verdicts = {v: sum(i["verdict"] == v for i in items) for v in {i["verdict"] for i in items}}
        log.info("run.done", "Đã ghi kết quả", items=len(items), calls=usage.calls, **verdicts)
        return Outcome(True, tuple(slots))

    def _fail(self, cmd: RunCommand, e: AgentError) -> Outcome:
        error = e.to_dict()
        log.warning("run.failed", "Lượt chạy lỗi", error_code=e.code, message_code=e.message_code)
        url = cmd.error_slot.get("url")
        if url:
            try:
                self.objects.put(
                    url,
                    json.dumps(error, ensure_ascii=False).encode(),
                    "application/json",
                    cmd.error_slot.get("maxBytes"),
                )
            except Exception as x:  # pylint: disable=broad-exception-caught  # không ghi được error.json vẫn báo FAILED
                log.warning("run.error_json.failed", "Không ghi được error.json", error=type(x).__name__)
        return Outcome(False, error=error)
