"""Checklist thẩm định: định nghĩa tiêu chí (đọc từ knowledge_base/checklists/*.yaml) và
kiểm tra hợp lệ."""

from __future__ import annotations

import hashlib
import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, model_validator
from src.config import KB_DIR
from src.schemas.audit import C4Level, DocKind, Severity

CHECKLIST_DIR = KB_DIR / "checklists"
CHECKLIST_FILES: dict[str, str] = {
    "sad": "sad.yaml",
    "lld": "lld.yaml",
    "sizing": "sizing.yaml",
    "cross": "cross.yaml",
}

Method = Literal["llm", "section_present", "sizing"]
SizingMetric = Literal[
    "inputs",
    "peak_tps",
    "cpu_cores",
    "cpu_util",
    "storage_gb",
    "ram_gb",
    "overprovision",
]
# Trọng số mặc định theo severity, dùng cho điểm tuân thủ (chỉ để theo dõi, KHÔNG quyết
# định verdict).
SEVERITY_WEIGHTS: dict[str, float] = {
    "critical": 10.0,
    "high": 5.0,
    "medium": 2.0,
    "low": 1.0,
}

_HASHED_FIELDS = {
    "id",
    "c4_level",
    "title",
    "severity",
    "method",
    "requirement",
    "pass_when",
    "fail_when",
    "na_when",
    "section_keywords",
    "sizing_metric",
    "compare",
}
_ID_PREFIX = {"sad": "SAD-", "lld": "LLD-", "sizing": "SIZ-", "cross": "XDOC-"}


class Criterion(BaseModel):
    id: str
    document: DocKind = "sad"  # gán từ trường `document` của file
    c4_level: C4Level
    area: str
    title: str
    severity: (
        Severity  # mức độ khi FAIL/MISSING; cố định theo tiêu chí, LLM không được chọn
    )
    recommendation: str
    weight: float | None = Field(default=None, gt=0)  # None -> theo SEVERITY_WEIGHTS
    method: Method = "llm"
    requirement: str = ""
    look_in: str = ""
    pass_when: str = ""
    fail_when: str = ""
    na_when: str = ""
    # từ khoá (không dấu) dùng để: (1) chỉ cho LLM vị trí có nhắc tới, (2) phản kiểm
    # MISSING
    keywords: list[str] = Field(default_factory=list)
    section_keywords: list[str] = Field(default_factory=list)  # method=section_present
    sizing_metric: SizingMetric | None = None  # method=sizing
    compare: list[Literal["sad", "lld", "sizing"]] = Field(
        default_factory=list
    )  # tài liệu cross

    @model_validator(mode="after")
    def _check(self) -> Criterion:
        if not re.fullmatch(r"[A-Z]+(-[A-Z0-9]+)+", self.id):
            raise ValueError(f"{self.id}: mã tiêu chí phải dạng ABC-XYZ-01")
        if not self.id.startswith(_ID_PREFIX[self.document]):
            raise ValueError(
                f"{self.id}: tiêu chí của {self.document} phải bắt đầu bằng "
                f"{_ID_PREFIX[self.document]}"
            )
        if self.method == "section_present" and not self.section_keywords:
            raise ValueError(f"{self.id}: method section_present cần section_keywords")
        if self.method == "sizing" and not self.sizing_metric:
            raise ValueError(f"{self.id}: method sizing cần sizing_metric")
        if self.method == "llm" and not (
            self.requirement and self.pass_when and self.fail_when
        ):
            raise ValueError(
                f"{self.id}: tiêu chí LLM cần requirement, pass_when, fail_when"
            )
        if self.document == "cross" and len(self.compare) < 2:
            raise ValueError(f"{self.id}: tiêu chí cross cần compare >= 2 tài liệu")
        return self

    @property
    def deterministic(self) -> bool:
        return self.method != "llm"

    @property
    def effective_weight(self) -> float:
        return (
            self.weight
            if self.weight is not None
            else SEVERITY_WEIGHTS[self.severity.value]
        )

    @property
    def content_hash(self) -> str:
        """Hash phần quyết định kết quả PASS/FAIL. Ngoại lệ gắn với hash này: tiêu chí
        đổi nội dung -> ngoại lệ cũ phải được xác nhận lại. Không tính keywords,
        look_in, area, recommendation (sửa chúng không đổi chuẩn).
        """
        fields = self.model_dump(include=_HASHED_FIELDS, mode="json")
        return hashlib.sha256(
            json.dumps(fields, sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()[:12]


class Checklist(BaseModel):
    criteria: list[Criterion]

    @model_validator(mode="after")
    def _unique(self) -> Checklist:
        seen: set[str] = set()
        for c in self.criteria:
            if c.id in seen:
                raise ValueError(f"Mã tiêu chí trùng: {c.id}")
            seen.add(c.id)
        return self

    def get(self, cid: str) -> Criterion | None:
        return self._by_id().get(cid)

    def for_document(self, doc: str, method: str | None = None) -> list[Criterion]:
        return [
            c
            for c in self.criteria
            if c.document == doc and (method is None or c.method == method)
        ]

    def order(self) -> dict[str, int]:
        return {c.id: i for i, c in enumerate(self.criteria)}

    def _by_id(self) -> dict[str, Criterion]:
        return {c.id: c for c in self.criteria}


def read_checklist_file(path: Path) -> list[Criterion]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    doc = data.get("document")
    if doc not in _ID_PREFIX:
        raise ValueError(
            f"{path.name}: trường `document` phải là một trong {list(_ID_PREFIX)}"
        )
    return [
        Criterion.model_validate({**c, "document": doc})
        for c in data.get("criteria") or []
    ]


def load_checklist(directory: Path = CHECKLIST_DIR) -> Checklist:
    return Checklist(
        criteria=[
            c
            for f in CHECKLIST_FILES.values()
            for c in read_checklist_file(directory / f)
        ]
    )


@lru_cache
def get_checklist() -> Checklist:
    return load_checklist()
