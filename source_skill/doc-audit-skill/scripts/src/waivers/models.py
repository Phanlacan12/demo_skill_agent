"""Ngoại lệ (waiver) và sổ thẩm định của từng dự án, lưu trong projects/<project_id>/
(commit vào git).

    projects/<project_id>/
      project.yaml      thông tin dự án (tuỳ chọn)
      waivers.yaml      ngoại lệ do hội đồng phê duyệt; mỗi ngoại lệ có history[]
                        chỉ ghi thêm
      reviews/<kỳ>.yaml quyết định của người thẩm định cho từng tiêu chí (src/review/)
      audit_log.jsonl   mỗi đợt CHỐT (review finalize) một dòng: kỳ, verdict, trạng
                        thái từng tiêu chí, điểm

Ngoại lệ không bao giờ được đưa vào prompt: agent chấm theo tài liệu, code áp ngoại lệ
sau (src/waivers/apply.py).
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, model_validator

PROJECTS_DIR = (
    Path.cwd() / "projects"
)  # bản skill: theo thư mục làm việc, không ghi vào thư mục skill
_PERIOD = re.compile(r"^(\d{4})-H([12])$")

WaiverType = Literal["conditional_pass", "not_applicable"]
WaiverStatus = Literal["active", "closed", "revoked"]
EventType = Literal["created", "extended", "closed", "revoked", "reconfirmed"]


def period_key(period: str) -> tuple[int, int]:
    """'2026-H1' -> (2026, 1) để so sánh kỳ. Kỳ sai định dạng -> ValueError."""
    m = _PERIOD.match(period)
    if not m:
        raise ValueError(f"Kỳ '{period}' không đúng định dạng YYYY-H1 / YYYY-H2")
    return int(m.group(1)), int(m.group(2))


class WaiverEvent(BaseModel):
    period: str
    event: EventType
    by: str
    note: str = ""
    at: str = Field(
        default_factory=lambda: datetime.now().isoformat(timespec="seconds")
    )
    expires: str | None = None  # extended: hạn mới
    criterion_hash: str | None = (
        None  # reconfirmed: hash tiêu chí tại thời điểm xác nhận lại
    )


class Waiver(BaseModel):
    id: str
    criterion_id: str
    criterion_hash: str = Field(
        description="Hash nội dung tiêu chí lúc duyệt; tiêu chí đổi -> cần xác nhận lại"
    )
    type: WaiverType = "conditional_pass"
    reason: str
    conditions: list[str] = Field(default_factory=list)  # điều kiện / cam kết khắc phục
    approved_by: str
    approved_in: str
    expires: str | None = None  # kỳ cuối cùng ngoại lệ còn hiệu lực (gồm cả kỳ đó)
    status: WaiverStatus = "active"
    history: list[WaiverEvent] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check(self) -> Waiver:
        period_key(self.approved_in)
        if self.type == "conditional_pass":
            if not self.expires:
                raise ValueError(
                    f"{self.id}: ngoại lệ conditional_pass phải có expires"
                )
            if not self.conditions:
                raise ValueError(
                    f"{self.id}: ngoại lệ conditional_pass phải có ít nhất một "
                    "điều kiện"
                )
        if self.expires and period_key(self.expires) < period_key(self.approved_in):
            raise ValueError(
                f"{self.id}: expires {self.expires} trước kỳ phê duyệt "
                f"{self.approved_in}"
            )
        return self

    @property
    def extensions(self) -> int:
        return sum(1 for e in self.history if e.event == "extended")

    @property
    def current_hash(self) -> str:
        """Hash tiêu chí được chấp nhận gần nhất (lúc duyệt, hoặc lần xác nhận lại sau
        cùng)."""
        confirmed = [
            e.criterion_hash
            for e in self.history
            if e.event == "reconfirmed" and e.criterion_hash
        ]
        return confirmed[-1] if confirmed else self.criterion_hash

    def in_effect(self, period: str) -> bool:
        """Còn hiệu lực ở kỳ `period`: active, đã được duyệt từ kỳ đó trở về trước, chưa
        quá hạn."""
        if self.status != "active" or period_key(self.approved_in) > period_key(period):
            return False
        return self.expires is None or period_key(period) <= period_key(self.expires)

    def expired_at(self, period: str) -> bool:
        return (
            self.status == "active"
            and self.expires is not None
            and period_key(period) > period_key(self.expires)
        )


class WaiverFile(BaseModel):
    project_id: str
    waivers: list[Waiver] = Field(default_factory=list)

    @model_validator(mode="after")
    def _unique(self) -> WaiverFile:
        ids = [w.id for w in self.waivers]
        if len(ids) != len(set(ids)):
            raise ValueError("waivers.yaml: mã ngoại lệ bị trùng")
        active = [w.criterion_id for w in self.waivers if w.status == "active"]
        dup = {c for c in active if active.count(c) > 1}
        if dup:
            raise ValueError(
                "waivers.yaml: nhiều ngoại lệ active cho cùng tiêu chí: "
                f"{', '.join(sorted(dup))}"
            )
        return self

    def get(self, waiver_id: str) -> Waiver:
        for w in self.waivers:
            if w.id == waiver_id:
                return w
        raise KeyError(f"Không có ngoại lệ {waiver_id}")


_HEADER = """\
# Ngoại lệ thẩm định của dự án. Mỗi ngoại lệ do hội đồng phê duyệt, có hạn (expires: \
kỳ cuối còn hiệu lực).
# Nên sửa bằng CLI để history được ghi đúng:  python -m src.waivers.cli --help
# Hướng dẫn: projects/README.md
"""


_REVIEW_HEADER = """\
# Quyết định của người thẩm định cho kỳ này. action: confirm (đồng ý với agent) | \
override (sửa kết luận).
# Nên sửa bằng CLI: python -m src.review.cli --help   ·   Hướng dẫn: projects/README.md
"""


class ProjectStore:
    """Đọc/ghi projects/<project_id>/."""

    def __init__(self, project_id: str, root: Path = PROJECTS_DIR):
        if not re.fullmatch(r"[A-Za-z0-9._-]+", project_id):
            raise ValueError(
                f"Mã dự án '{project_id}' chỉ được gồm chữ, số, '.', '_', '-'"
            )
        self.project_id = project_id
        self.dir = root / project_id

    @property
    def waivers_path(self) -> Path:
        return self.dir / "waivers.yaml"

    @property
    def audit_log_path(self) -> Path:
        return self.dir / "audit_log.jsonl"

    def review_path(self, period: str) -> Path:
        period_key(period)
        return self.dir / "reviews" / f"{period}.yaml"

    def load_review(self, period: str):
        from src.review.models import ReviewFile

        path = self.review_path(period)
        if not path.exists():
            return ReviewFile(project_id=self.project_id, period=period)
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return ReviewFile.model_validate(
            {"project_id": self.project_id, "period": period, **data}
        )

    def save_review(self, rf) -> None:
        path = self.review_path(rf.period)
        path.parent.mkdir(parents=True, exist_ok=True)
        body = yaml.safe_dump(
            rf.model_dump(mode="json", exclude_none=True),
            allow_unicode=True,
            sort_keys=False,
            width=120,
        )
        path.write_text(_REVIEW_HEADER + body, encoding="utf-8")

    def load_waivers(self) -> WaiverFile:
        if not self.waivers_path.exists():
            return WaiverFile(project_id=self.project_id)
        data = yaml.safe_load(self.waivers_path.read_text(encoding="utf-8")) or {}
        return WaiverFile.model_validate({"project_id": self.project_id, **data})

    def save_waivers(self, wf: WaiverFile) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        body = yaml.safe_dump(
            wf.model_dump(mode="json", exclude_none=True),
            allow_unicode=True,
            sort_keys=False,
            width=120,
        )
        self.waivers_path.write_text(_HEADER + body, encoding="utf-8")

    def audit_log(self) -> list[dict]:
        if not self.audit_log_path.exists():
            return []
        lines = self.audit_log_path.read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines if line.strip()]

    def previous_audit(self, period: str) -> dict | None:
        """Đợt đã chốt gần nhất TRƯỚC kỳ `period` (chốt lại cùng kỳ không so với chính
        nó)."""
        earlier = [
            e for e in self.audit_log() if period_key(e["period"]) < period_key(period)
        ]
        return (
            max(
                earlier,
                key=lambda e: (period_key(e["period"]), e.get("generated_at", "")),
            )
            if earlier
            else None
        )

    def append_audit(self, entry: dict) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        with self.audit_log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
