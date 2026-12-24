"""Quyết định của người thẩm định cho từng tiêu chí, lưu ở
projects/<mã>/reviews/<kỳ>.yaml (commit vào git).

Khác với ngoại lệ (waiver):
- review override: agent/code kết luận SAI sự thật -> người thẩm định sửa kết luận (VD
  agent nói MISSING nhưng tài liệu có ở mục 4.2). Kết quả cuối thay đổi; kết luận gốc
  của agent vẫn được giữ để đo độ chính xác.
- waiver: kết luận ĐÚNG (lỗi có thật) nhưng hội đồng chấp nhận có điều kiện / quyết định
  không áp dụng.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, model_validator
from src.schemas.audit import SourceDoc

ReviewAction = Literal["confirm", "override"]
FinalStatus = Literal["PASS", "FAIL", "MISSING", "NA"]


class ReviewEvidence(BaseModel):
    document: SourceDoc
    location: str = Field(description="Mục/trang/sheet mà người thẩm định thấy")
    quote: str = Field(
        default="", description="Trích dẫn; để trống nếu bằng chứng là hình/sơ đồ"
    )


class ReviewDecision(BaseModel):
    criterion_id: str
    action: ReviewAction
    agent_status: str = Field(
        description="Kết luận của agent tại thời điểm duyệt; agent chạy lại ra kết quả "
        "khác -> quyết định bị coi là cũ (stale) và không được áp"
    )
    status: FinalStatus | None = None  # bắt buộc khi override
    reason: str = ""
    evidence: list[ReviewEvidence] = Field(default_factory=list)
    reviewer: str
    at: str = Field(
        default_factory=lambda: datetime.now().isoformat(timespec="seconds")
    )

    @model_validator(mode="after")
    def _check(self) -> ReviewDecision:
        if self.action == "override":
            if not self.status:
                raise ValueError(f"{self.criterion_id}: override cần status mới")
            if self.status == self.agent_status:
                raise ValueError(
                    f"{self.criterion_id}: status mới trùng kết luận của agent; "
                    "dùng confirm"
                )
            if not self.reason.strip():
                raise ValueError(f"{self.criterion_id}: override cần lý do")
            if self.status in ("PASS", "FAIL") and not self.evidence:
                raise ValueError(
                    f"{self.criterion_id}: override thành {self.status} cần bằng "
                    "chứng (vị trí)"
                )
        elif self.agent_status == "NEEDS_REVIEW":
            raise ValueError(
                f"{self.criterion_id}: kết quả NEEDS_REVIEW phải override thành "
                "trạng thái cụ thể"
            )
        return self


class ReviewFile(BaseModel):
    project_id: str
    period: str
    decisions: list[ReviewDecision] = Field(default_factory=list)

    @model_validator(mode="after")
    def _unique(self) -> ReviewFile:
        ids = [d.criterion_id for d in self.decisions]
        dup = {i for i in ids if ids.count(i) > 1}
        if dup:
            raise ValueError(
                f"Mỗi tiêu chí chỉ một quyết định; trùng: {', '.join(sorted(dup))}"
            )
        return self

    def upsert(self, d: ReviewDecision) -> None:
        self.decisions = [
            x for x in self.decisions if x.criterion_id != d.criterion_id
        ] + [d]
