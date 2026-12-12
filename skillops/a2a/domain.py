"""Nghiệp vụ thuần của agent: lỗi `ar.error.v1`, kết luận mỗi văn bản (`ItemResult`), `ResultDocument`, báo cáo.

Không I/O, không framework. Mọi đối tượng trả ra khớp `a2a.schema.json` của hợp đồng agent-a2a/v1 1.8.0
(`additionalProperties: false`): không thêm trường lạ.

Cách ghép kết quả phân loại vào hợp đồng chấm theo tiêu chí:
- mỗi văn bản một `ItemResult`, `criterionCode` = PLVB-01, PLVB-02… theo thứ tự văn bản;
- AI (deepagents + skill) trả `{don_vi, ly_do}`; agent **tự kiểm** từ khoá trong `ly_do` có thật trong văn bản (đã che)
  → `pass`, hạng căn cứ A, độ tin cậy 0.95, trích dẫn `citationValid: true`;
- không kiểm được (đơn vị mặc định, đơn vị ngoài bảng định tuyến, câu trả lời không phải JSON) → `needs_human`,
  hạng C, 0.5, kèm `opinions`. Độ tin cậy suy từ hạng căn cứ, không lấy số AI tự cho.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

INPUT_KEY = "van-ban"  # declaration.inputs[].key — duy nhất được phép ở MissingInput.inputKey / userAction.inputKey
INPUT_LABEL = "Văn bản đến"
OPTION_KEY = "trich-yeu"  # declaration.options[].key
CRITERION_PREFIX = "PLVB"
QUOTE_CONTEXT = 120  # số ký tự lấy thêm hai bên từ khoá khi trích dẫn
MAX_EVIDENCE = 3
GRADE = {"A": 0.95, "B": 0.85, "C": 0.5}  # hạng căn cứ → độ tin cậy (như agent mẫu)
VERDICT_LABEL = {
    "pass": "Đạt",
    "fail": "Không đạt",
    "na": "Không áp dụng",
    "needs_human": "Cần người xem",
    "not_evaluated": "Chưa đánh giá",
    "not_reviewed": "Chưa xét",
}


# ── lỗi (ErrorDocument ar.error.v1) ──────────────────────────────────────────────────────────────────────────────────
class AgentError(Exception):
    """Lỗi của lượt chạy → error.json. `detail` viết tiếng Anh, không chữ tài liệu / tên tệp / URL / khoá (≤ 500)."""

    def __init__(  # pylint: disable=too-many-arguments  # một tham số cho mỗi trường của ErrorDocument
        self,
        code: str,
        message_code: str,
        stage: str,
        detail: str,
        *,
        retryable: bool = False,
        delete_original: bool = False,
        user_action: dict[str, Any] | None = None,
    ):
        super().__init__(detail)
        self.code, self.message_code, self.stage, self.detail = code, message_code, stage, detail[:500]
        self.retryable, self.delete_original, self.user_action = retryable, delete_original, user_action
        self.usage: dict[str, Any] | None = None  # usage cộng dồn — bắt buộc trong error.json nếu đã gọi AI (direct)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "schema": "ar.error.v1",
            "errorCode": self.code,
            "messageCode": self.message_code,
            "stage": self.stage,
            "retryable": self.retryable,
            "deleteOriginal": self.delete_original,
            "detail": self.detail,
        }
        if self.user_action:
            out["userAction"] = self.user_action
        if self.usage and (self.usage.get("calls") or self.usage.get("failedCalls")):
            out["usage"] = self.usage
        return out


def replace_input(title: str, detail: str) -> dict[str, Any]:
    """userAction: người chạy thay / bổ sung văn bản đến rồi chạy lại."""
    return {"kind": "replace_input", "actor": "runner", "inputKey": INPUT_KEY, "title": title, "detail": detail}


def invalid_command(detail: str) -> AgentError:
    return AgentError("invalid_command", "TASK-400", "score", detail)


def need_ai_key(detail: str) -> AgentError:
    """Card chỉ khai `[direct]`: lệnh không mang kết nối AI dùng được → invalid_command / AGT-004 + việc cần làm."""
    return AgentError(
        "invalid_command",
        "AGT-004",
        "score",
        detail,
        user_action={
            "kind": "contact_admin",
            "actor": "runner",
            "title": "Chọn kết nối AI có khoá API",
            "detail": (
                "Agent này không dùng LLM gateway: nó tự gọi Anthropic API bằng khoá của kết nối AI bạn chọn, do nền "
                "tảng mã hoá giao xuống. Chọn kết nối AI loại Anthropic API có lưu khoá và cho phép giao khoá cho "
                "agent rồi chạy lại; chưa có thì khai ở Cấu hình AI › Nhà cung cấp AI."
            ),
        },
    )


def provider_not_allowed() -> AgentError:
    """Nhà cung cấp AI từ chối khoá (401 / 403)."""
    return AgentError(
        "provider_not_allowed",
        "AGT-003",
        "score",
        "AI provider rejected the API key of the AI connection",
        user_action={
            "kind": "contact_admin",
            "actor": "runner",
            "title": "Kiểm tra khoá API của kết nối AI",
            "detail": "Nhà cung cấp AI từ chối khoá của kết nối AI đã chọn. Cập nhật khoá ở Cấu hình AI rồi chạy lại.",
        },
    )


def provider_unavailable(detail: str) -> AgentError:
    return AgentError("provider_unavailable", "AGT-002", "score", detail, retryable=True)


def internal(detail: str, *, retryable: bool = False) -> AgentError:
    return AgentError("internal", "AGT-001", "score", detail, retryable=retryable)


def input_invalid(message_code: str, detail: str, *, retryable: bool = False) -> AgentError:
    return AgentError(
        "input_invalid",
        message_code,
        "read",
        detail,
        retryable=retryable,
        user_action=None if retryable else replace_input("Tải lại văn bản đến", "Tải lại tệp văn bản rồi chạy lại"),
    )


def parse_failed(detail: str) -> AgentError:
    return AgentError(
        "parse_failed",
        "AGT-102",
        "read",
        detail,
        user_action=replace_input("Không đọc được văn bản", "Kiểm tra tệp mở được và có nội dung, rồi tải lại"),
    )


def unsupported_format(detail: str) -> AgentError:
    return AgentError(
        "unsupported_format",
        "AGT-103",
        "read",
        detail,
        user_action=replace_input("Định dạng tệp chưa hỗ trợ", "Chọn tệp .docx, .md hoặc .txt rồi chạy lại"),
    )


def secret_document() -> AgentError:
    """Văn bản mang dấu độ mật: không gửi AI, nền tảng xoá bản gốc."""
    return AgentError(
        "secret_document",
        "MASK-001",
        "read",
        "document carries a state-secret classification mark",
        delete_original=True,
        user_action=replace_input(
            "Không xử lý văn bản mật",
            "Văn bản mang dấu độ mật không được gửi AI. Bỏ văn bản này khỏi lượt chạy rồi chạy lại.",
        ),
    )


# ── văn bản và kết luận ──────────────────────────────────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class Doc:
    """Một văn bản của lượt: ref = docRef trích dẫn (fileId của nền tảng hoặc "trich-yeu"), label = tên hiển thị."""

    ref: str
    label: str
    text: str


@dataclass(frozen=True)
class ItemContext:
    """Phần chung của mọi ItemResult trong lượt."""

    agent_version: str
    criteria_set_version: str  # = số version skill trong MLflow Skill Registry
    prompt_version: str = ""  # = metadata.version của SKILL.md
    prompt_hash: str = ""  # = digest MLflow nếu là sha256 hex
    units: tuple[str, ...] = ()  # đơn vị trong bảng định tuyến của skill (rỗng = không kiểm)
    default_unit: str = ""


def criterion_code(index: int) -> str:
    return f"{CRITERION_PREFIX}-{index:02d}"


def _base(index: int, ctx: ItemContext, model: str) -> dict[str, Any]:
    item: dict[str, Any] = {
        "criterionCode": criterion_code(index),
        "redLight": False,
        "agentVersion": ctx.agent_version,
        "criteriaSetVersion": ctx.criteria_set_version,
    }
    if ctx.prompt_version:
        item["promptVersion"] = ctx.prompt_version[:64]
    if re.fullmatch(r"[0-9a-f]{64}", ctx.prompt_hash or ""):
        item["promptHash"] = ctx.prompt_hash
    if model:
        item["model"] = model[:200]
    return item


def find_keywords(text: str, keywords: list[str]) -> list[tuple[str, int, int]]:
    """Từ khoá có thật trong văn bản (không phân biệt hoa thường, khoảng trắng bất kỳ) → [(từ khoá, đầu, cuối)]."""
    found = []
    for kw in keywords:
        parts = kw.split()
        if not parts:
            continue
        m = re.search(r"\s+".join(re.escape(p) for p in parts), text, re.IGNORECASE)
        if m:
            found.append((kw, m.start(), m.end()))
    return found


def _citation(doc: Doc, text: str, start: int, end: int, valid: bool) -> dict[str, Any]:
    """Trích dẫn nguyên văn (đã che) quanh [start, end)."""
    a, b = max(0, start - QUOTE_CONTEXT), min(len(text), end + QUOTE_CONTEXT)
    quote = text[a:b].strip()[:2000] or "(trống)"
    location = f"{doc.label}, ký tự {start + 1}–{end}" if valid else f"{doc.label}, đầu văn bản"
    return {"docRef": doc.ref[:128], "location": location[:300], "quote": quote, "citationValid": valid}


def to_item(index: int, doc: Doc, masked: str, out: dict[str, Any], *, ctx: ItemContext, model: str) -> dict[str, Any]:
    """Kết luận của một văn bản từ câu trả lời của skill (`{don_vi, ly_do, valid_json}`) trên văn bản đã che."""
    item = _base(index, ctx, model)
    unit = out.get("don_vi") if out.get("valid_json") else None
    unit = unit.strip() if isinstance(unit, str) else None
    keywords = [k.strip() for k in str(out.get("ly_do") or "").split(",") if k.strip()]
    found = find_keywords(masked, keywords) if unit else []
    known = not ctx.units or unit in ctx.units

    if unit and known and found:
        grade = "A"
        item.update(
            verdict="pass",
            source="ai",
            evidenceGrade=grade,
            confidence=GRADE[grade],
            reason=f"Chuyển: {unit} — từ khoá khớp trong văn bản: {', '.join(k for k, _, _ in found)}."[:4000],
            evidence=[_citation(doc, masked, a, b, True) for _, a, b in found[:MAX_EVIDENCE]],
        )
        return item

    if not unit:
        why = "AI không trả kết quả đúng định dạng {don_vi, ly_do}"
    elif not known:
        why = f'AI trả đơn vị "{unit}" không có trong bảng định tuyến của skill'
    elif unit == ctx.default_unit:
        why = f'không khớp từ khoá định tuyến nào, AI dùng đơn vị mặc định "{unit}"'
    else:
        why = f'AI chọn "{unit}" nhưng không tìm thấy từ khoá nêu làm lý do trong văn bản'
    grade = "C"
    item.update(
        verdict="needs_human",
        source="ai",
        evidenceGrade=grade,
        confidence=GRADE[grade],
        reason=f"Cần người xác định đơn vị xử lý: {why}."[:4000],
        evidence=[_citation(doc, masked, 0, min(len(masked), 1), False)],
        opinions=[
            f"AI gợi ý: {unit}" if unit else "AI không đưa ra được đơn vị",
            "Căn cứ: không kiểm được từ khoá định tuyến trong văn bản — hạng C, độ tin cậy 0.5",
        ],
    )
    return item


def not_evaluated_item(index: int, ctx: ItemContext, model: str, reason: str) -> dict[str, Any]:
    """Văn bản chưa được đánh giá vì lý do kỹ thuật (hết hạn chót, chạm trần chi phí)."""
    item = _base(index, ctx, model)
    item.update(verdict="not_evaluated", source="ai", confidence=0, evidence=[], reason=reason[:4000])
    return item


def not_reviewed_item(ctx: ItemContext) -> dict[str, Any]:
    """Lượt không có văn bản nào (khe `van-ban` khai recommended): Chưa xét, nêu đầu vào cần bổ sung."""
    item = _base(1, ctx, "")
    item.update(
        verdict="not_reviewed",
        source="rule",
        confidence=0,
        evidence=[],
        reason="Chưa có văn bản đến hay trích yếu để phân loại.",
        missingInputs=[
            {"inputKey": INPUT_KEY, "label": INPUT_LABEL, "reason": "Chưa tải văn bản đến và chưa nhập trích yếu"}
        ],
    )
    return item


def result_document(correlation: dict[str, Any], items: list[dict[str, Any]], usage: dict[str, Any]) -> dict[str, Any]:
    """ResultDocument (khe `result`)."""
    return {
        "jobId": correlation.get("jobId") or CRITERION_PREFIX,
        "commandId": correlation["commandId"],
        "mode": correlation.get("mode") or "review",
        "items": items,
        "usage": usage,
    }


# ── báo cáo (khe artifact-1, markdown) ───────────────────────────────────────────────────────────────────────────────
def _cell(s: str) -> str:
    return s.replace("|", "/").replace("\n", " ")


def render_report(  # pylint: disable=too-many-arguments  # các dòng đầu của báo cáo
    items: list[dict[str, Any]],
    docs: list[Doc],
    ctx: ItemContext,
    *,
    skill: str,
    model: str,
    masked: int,
    max_input_chars: int,
) -> str:
    counts = {v: sum(i["verdict"] == v for i in items) for v in VERDICT_LABEL}
    labels = {criterion_code(n): d.label for n, d in enumerate(docs, 1)}
    out = [
        "# Phân loại văn bản đến",
        "",
        f"- Skill: `{skill}` (bộ tiêu chí phiên bản {ctx.criteria_set_version}), agent {ctx.agent_version}",
        f"- AI: {model or 'không gọi AI'}; gửi tối đa {max_input_chars} ký tự đầu mỗi văn bản, đã che dữ liệu cá nhân",
        f"- Kết quả: {counts['pass']}/{len(items)} Đạt · {counts['needs_human']} Cần người xem · "
        f"{counts['not_evaluated']} Chưa đánh giá · {counts['not_reviewed']} Chưa xét",
        "- Độ tin cậy suy từ hạng căn cứ: A (từ khoá có trong văn bản, máy đã kiểm) = 0.95, C = 0.5",
        "",
        "## Tổng hợp",
        "",
        "| Mã | Văn bản | Kết luận | Hạng | Tin cậy |",
        "|---|---|---|---|---|",
    ]
    out += [
        f"| {i['criterionCode']} | {_cell(labels.get(i['criterionCode'], '—'))} | {VERDICT_LABEL[i['verdict']]} | "
        f"{i.get('evidenceGrade', '—')} | {i['confidence']:.2f} |"
        for i in items
    ]
    out += ["", "## Chi tiết"]
    for i in items:
        out += [
            "",
            f"### {i['criterionCode']} — {VERDICT_LABEL[i['verdict']]}",
            "",
            f"- **Lý do:** {_cell(i['reason'])}",
        ]
        out += [
            f"- **Trích dẫn** ({e['location']}): “{_cell(e['quote'])}”" for e in i["evidence"] if e["citationValid"]
        ]
        out += [f"- **Ý kiến:** {_cell(o)}" for o in i.get("opinions", [])]
    out += ["", f"Đã che: {masked} mục (email, số điện thoại)."]
    return "\n".join(out)
