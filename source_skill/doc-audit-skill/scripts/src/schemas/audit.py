"""Pydantic models dùng chung cho lớp deterministic, LLM và reporter.

Đơn vị kết quả là `CriterionResult`: mỗi tiêu chí trong checklist
(knowledge_base/checklists/*.yaml) có đúng một kết quả, gồm trạng thái, bằng chứng trích
nguyên văn và vị trí trong tài liệu.
"""

from datetime import datetime
from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field

DocKind = Literal["sad", "lld", "sizing", "cross"]
SourceDoc = Literal["sad", "lld", "sizing"]
Verdict = Literal["PASS", "PASS_WITH_CONDITIONS", "FAIL"]
# Mô hình C4: context (C1), container (C2), component (C3), code (C4) + deployment và
# cross_cutting (NFR, bảo mật...)
C4Level = Literal[
    "context", "container", "component", "code", "deployment", "cross_cutting"
]
C4_LEVELS: tuple[str, ...] = (
    "context",
    "container",
    "component",
    "code",
    "deployment",
    "cross_cutting",
)
# Xử lý theo ngoại lệ của dự án (projects/<id>/waivers.yaml), do code áp sau khi chấm
# (src/waivers/apply.py):
# - waived:          lỗi được hội đồng chấp nhận có điều kiện, ngoại lệ còn hạn ->
#                    không chặn, verdict tối đa PWC
# - na_by_decision:  hội đồng quyết định tiêu chí không áp dụng cho dự án -> không tính
#                    lỗi
# - waiver_expired:  có ngoại lệ nhưng đã quá hạn -> tính lỗi bình thường
# - waiver_stale:    tiêu chí đã đổi nội dung sau khi duyệt ngoại lệ -> tính lỗi, cần
#                    hội đồng xác nhận lại
# - resolved:        có ngoại lệ còn hạn nhưng kỳ này đã PASS -> đề xuất đóng ngoại lệ
Disposition = Literal[
    "waived", "na_by_decision", "waiver_expired", "waiver_stale", "resolved"
]


class Severity(str, Enum):
    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"

    @property
    def rank(self) -> int:
        return list(Severity).index(self)


class Status(str, Enum):
    PASS = "PASS"  # đạt pass_when, có bằng chứng đã kiểm chứng
    # có đề cập nhưng sai/thiếu so với pass_when, có bằng chứng đã kiểm chứng
    FAIL = "FAIL"
    MISSING = "MISSING"  # tài liệu không đề cập
    NA = "NA"  # không áp dụng (thoả na_when)
    # không đủ căn cứ / bằng chứng không kiểm chứng được -> người thẩm định xem
    NEEDS_REVIEW = "NEEDS_REVIEW"

    @property
    def is_defect(self) -> bool:
        return self in (Status.FAIL, Status.MISSING)


# Cờ gắn vào kết quả khi code hạ trạng thái hoặc phát hiện bất thường (xem
# src/checklist/assess.py)
FLAG_EVIDENCE_UNVERIFIED = (
    "evidence_unverified"  # LLM trích dẫn không khớp nguyên văn tài liệu
)
FLAG_EVIDENCE_REQUIRED = "evidence_required"  # PASS/FAIL nhưng không có trích dẫn
FLAG_EVIDENCE_DOC_MISSING = (
    "evidence_doc_missing"  # cross: thiếu bằng chứng từ một tài liệu cần đối chiếu
)
FLAG_KEYWORD_FOUND = (
    "missing_but_keyword_found"  # LLM nói MISSING nhưng tài liệu có từ khoá liên quan
)
FLAG_NOT_ANSWERED = "not_answered"  # LLM không trả kết quả cho tiêu chí
FLAG_AGENT_ERROR = "agent_error"  # lời gọi LLM lỗi
FLAG_SECTION_THIN = "section_thin"  # section có nhưng gần như trống
FLAG_LLM_SKIPPED = "llm_skipped"  # chạy --no-llm
# bằng chứng lấy từ mô tả hình do máy đọc -> đối chiếu hình gốc
FLAG_EVIDENCE_FROM_FIGURE = "evidence_from_figure"
FLAG_INPUT_INCOMPLETE = (
    "input_incomplete"  # MISSING nhưng tài liệu đọc không đủ (parser sót / bị cắt)
)


class Evidence(BaseModel):
    document: SourceDoc
    location: str = Field(
        description="Section path (SAD/LLD) hoặc Sheet!rowN (sizing), do code xác định"
    )
    quote: str
    verified: bool = Field(
        description="True nếu code tìm thấy quote nguyên văn trong tài liệu"
    )


class CriterionResult(BaseModel):
    criterion_id: str
    document: DocKind
    c4_level: C4Level
    area: str
    title: str
    severity: Severity
    method: Literal["deterministic", "llm"]
    status: Status
    observed: str = ""  # tài liệu thực sự nói gì về tiêu chí
    reason: str = ""  # đối chiếu observed với pass_when/fail_when
    evidence: list[Evidence] = Field(default_factory=list)
    recommendation: str | None = (
        None  # lấy từ checklist khi FAIL/MISSING, không do LLM viết
    )
    flags: list[str] = Field(default_factory=list)
    disposition: Disposition | None = None
    waiver_id: str | None = None
    previous_status: str | None = (
        # trạng thái ở kỳ thẩm định chính thức trước (projects/<id>/audit_log.jsonl)
        None
    )
    weight: float = (
        1.0  # trọng số cho điểm tuân thủ (checklist), không ảnh hưởng verdict
    )
    # Duyệt của người thẩm định (projects/<id>/reviews/<kỳ>.yaml, áp ở bước finalize):
    # status là kết luận CUỐI; agent_status giữ kết luận của agent/code trước khi duyệt.
    agent_status: Status | None = None
    review_action: Literal["confirm", "override"] | None = None
    reviewed_by: str | None = None
    review_note: str | None = None

    @property
    def is_open_defect(self) -> bool:
        """Lỗi còn hiệu lực: FAIL/MISSING và không được ngoại lệ miễn."""
        return self.status.is_defect and self.disposition not in (
            "waived",
            "na_by_decision",
        )


# ------------------------------------------------------------ structured output của LLM


class EvidenceDraft(BaseModel):
    document: SourceDoc | None = Field(
        default=None,
        description=(
            "Tài liệu chứa trích dẫn; bắt buộc với tiêu chí đối chiếu nhiều tài liệu"
        ),
    )
    quote: str = Field(
        description="Trích NGUYÊN VĂN một đoạn liên tục trong tài liệu, "
        "tối đa 300 ký tự"
    )


class Assessment(BaseModel):
    criterion_id: str = Field(description="Mã tiêu chí, giữ nguyên như trong checklist")
    status: Literal["PASS", "FAIL", "MISSING", "NA", "NEEDS_REVIEW"]
    observed: str = Field(
        description="Tóm tắt điều tài liệu thực sự nói về tiêu chí, tối đa 200 ký tự; "
        "'Không đề cập' nếu không có"
    )
    evidence: list[EvidenceDraft] = Field(
        default_factory=list, description="Bắt buộc với PASS/FAIL; để trống với MISSING"
    )
    reason: str = Field(
        description="1-2 câu đối chiếu observed với pass_when/fail_when/na_when"
    )


class AssessmentList(BaseModel):
    results: list[Assessment] = Field(default_factory=list)


# ---------------------------------------------------------------- sizing


class SizingCheck(BaseModel):
    metric: str
    unit: str = ""
    declared: float | None = None
    computed: float | None = None
    deviation: float | None = None  # (declared - computed) / computed
    status: Literal["ok", "warn", "fail", "skipped"] = "ok"
    formula: str = ""
    note: str = ""


class SizingResult(BaseModel):
    inputs: dict[str, float] = Field(default_factory=dict)
    missing_inputs: list[str] = Field(default_factory=list)
    computed: dict[str, float] = Field(default_factory=dict)
    checks: list[SizingCheck] = Field(default_factory=list)

    def check(self, metric: str) -> SizingCheck | None:
        return next((c for c in self.checks if c.metric == metric), None)


# ---------------------------------------------------------------- báo cáo


class WaiverRef(BaseModel):
    """Một ngoại lệ được xét trong kỳ này, kèm kết quả kỳ này và cách xử lý."""

    waiver_id: str
    criterion_id: str
    type: str
    title: str = ""
    severity: Severity | None = None
    result_status: str  # trạng thái tiêu chí kỳ này (NOT_ASSESSED nếu không đánh giá)
    disposition: Disposition | None = None
    reason: str
    conditions: list[str] = Field(default_factory=list)
    approved_by: str
    approved_in: str
    expires: str | None = None
    extensions: int = 0


class FollowUp(BaseModel):
    """Theo dõi giữa các kỳ: ngoại lệ và thay đổi so với kỳ thẩm định chính thức
    trước."""

    previous_period: str | None = None
    waivers: list[WaiverRef] = Field(default_factory=list)
    regressions: list[str] = Field(
        default_factory=list
    )  # kỳ trước PASS, kỳ này FAIL/MISSING
    fixed: list[str] = Field(default_factory=list)  # kỳ trước FAIL/MISSING, kỳ này PASS

    def by_disposition(self, *dispositions: str) -> list[WaiverRef]:
        return [w for w in self.waivers if w.disposition in dispositions]


class ScoreItem(BaseModel):
    score: float | None = (
        None  # trọng số PASS / trọng số tiêu chí đã kết luận (PASS/FAIL/MISSING), 0..1
    )
    coverage: float | None = (
        # trọng số đã kết luận / trọng số mọi tiêu chí áp dụng được (gồm cần xem, chưa
        # đánh giá)
        None
    )
    passed_weight: float = 0.0
    decided_weight: float = 0.0
    total_weight: float = 0.0


class ComplianceScore(BaseModel):
    """Điểm tuân thủ có trọng số: để theo dõi giữa các kỳ/dự án, KHÔNG quyết định
    verdict."""

    overall: ScoreItem
    by_document: dict[str, ScoreItem] = Field(default_factory=dict)
    by_c4: dict[str, ScoreItem] = Field(default_factory=dict)
    previous_overall: float | None = None  # điểm tổng của đợt chính thức kỳ trước


class ReviewSummary(BaseModel):
    """Kết quả bước duyệt của người thẩm định."""

    reviewers: list[str] = Field(default_factory=list)
    confirmed: list[str] = Field(default_factory=list)
    overridden: list[str] = Field(default_factory=list)
    stale: list[str] = Field(
        default_factory=list
    )  # quyết định lập trên kết quả agent khác (agent đã chạy lại)
    pending: list[str] = Field(default_factory=list)  # còn NEEDS_REVIEW sau duyệt
    finalized_by: str | None = None
    finalized_at: datetime | None = None


class LLMUsage(BaseModel):
    calls: int = 0
    failed_calls: int = 0
    input_tokens: int = 0  # tổng input, đã gồm cả phần đọc/ghi cache
    output_tokens: int = 0
    cache_read_tokens: int = 0  # input đọc từ prompt cache (~10% giá input)
    cache_creation_tokens: int = 0  # input ghi vào cache lần đầu (~125% giá input)
    total_latency_s: float = (
        0.0  # tổng thời gian các call (các agent chạy song song nên > thời gian thực)
    )


class AuditReport(BaseModel):
    run_id: str
    project_name: str
    period: str
    generated_at: datetime = Field(default_factory=datetime.now)
    model: str | None = None
    prompt_version: str | None = (
        None  # hash toàn bộ prompt + checklist (src/agents/versioning.py)
    )
    agent_prompt_hashes: dict[str, str] = Field(default_factory=dict)
    checklist_version: str | None = None  # hash các file checklist
    code_version: str | None = (
        None  # git short sha (+ "-dirty" nếu src/ hoặc knowledge_base/ có thay đổi)
    )
    llm_usage: LLMUsage | None = None
    input_files: dict[str, str] = Field(default_factory=dict)
    # tài liệu -> vấn đề làm thiếu nội dung đầu vào (parser đọc không đủ, bị cắt vì
    # dài); MISSING trên tài liệu đó đã được chuyển NEEDS_REVIEW. input_notes: thông tin
    # thêm (hình không đọc được, mục lục bị bỏ).
    input_warnings: dict[str, list[str]] = Field(default_factory=dict)
    input_notes: dict[str, list[str]] = Field(default_factory=dict)
    reused_results: list[str] = Field(
        default_factory=list
    )  # tiêu chí dùng lại câu trả lời LLM đã lưu (đầu vào không đổi)
    verdict: Verdict = "PASS"
    summary: str = ""
    results: list[CriterionResult] = Field(default_factory=list)
    not_assessed: list[str] = Field(
        default_factory=list
    )  # tiêu chí chưa đánh giá (--no-llm / thiếu tài liệu)
    sizing: SizingResult | None = None
    official: bool = (
        # True: đã chốt (finalize) sau duyệt và ghi vào projects/<id>/audit_log.jsonl
        False
    )
    follow_up: FollowUp | None = None
    score: ComplianceScore | None = None
    review: ReviewSummary | None = None
    agent_summary: str | None = (
        # tóm tắt agent viết trước khi người thẩm định duyệt (giữ lại khi finalize)
        None
    )

    def defects(self) -> list[CriterionResult]:
        """Lỗi còn hiệu lực (không tính lỗi đã được ngoại lệ miễn), sắp theo mức độ."""
        return sorted(
            (r for r in self.results if r.is_open_defect), key=lambda r: r.severity.rank
        )

    def waived(self) -> list[CriterionResult]:
        return [r for r in self.results if r.disposition == "waived"]

    def count_by_status(
        self, document: str | None = None, c4_level: str | None = None
    ) -> dict[str, int]:
        counts = {s.value: 0 for s in Status}
        for r in self.results:
            if (document is None or r.document == document) and (
                c4_level is None or r.c4_level == c4_level
            ):
                counts[r.status.value] += 1
        return counts

    def count_defects_by_severity(self) -> dict[str, int]:
        counts = {s.value: 0 for s in Severity}
        for r in self.results:
            if r.is_open_defect:
                counts[r.severity.value] += 1
        return counts

    @staticmethod
    def compute_verdict(results: list[CriterionResult]) -> Verdict:
        """Chỉ tính lỗi còn hiệu lực (ngoại lệ còn hạn không chặn):
        critical FAIL/MISSING -> FAIL; high FAIL/MISSING, critical/high chưa kết luận
        được, hoặc có lỗi đang được miễn có điều kiện -> PASS_WITH_CONDITIONS; còn lại
        -> PASS."""
        defect = {r.severity for r in results if r.is_open_defect}
        review = {
            r.severity
            for r in results
            if r.status == Status.NEEDS_REVIEW and r.disposition != "na_by_decision"
        }
        waived = any(r.disposition == "waived" for r in results)
        if Severity.CRITICAL in defect:
            return "FAIL"
        if (
            Severity.HIGH in defect
            or review & {Severity.CRITICAL, Severity.HIGH}
            or waived
        ):
            return "PASS_WITH_CONDITIONS"
        return "PASS"
