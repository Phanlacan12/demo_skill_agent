"""Đọc bảng thông số sizing từ .xlsx / .docx -> JSON có cấu trúc.

Giả định layout dạng key-value: mỗi dòng có [Tên thông số, Giá trị, (Đơn vị)].
Tên thông số được chuẩn hoá qua bảng ALIASES (hỗ trợ cả tiếng Việt có/không dấu).
Dòng nào không map được vẫn giữ lại trong `unmapped` để LLM tham khảo.
"""

from __future__ import annotations

import re
from pathlib import Path

from pydantic import BaseModel, Field
from src.parsers.doc_parser import normalize, table_to_markdown

# canonical_key -> các tên có thể gặp (đã normalize: bỏ dấu, lowercase)
ALIASES: dict[str, list[str]] = {
    "dau": [
        "dau",
        "daily active users",
        "so nguoi dung hoat dong/ngay",
        "nguoi dung hoat dong hang ngay",
    ],
    "ccu": ["ccu", "concurrent users", "so nguoi dung dong thoi"],
    "req_per_user_per_day": [
        "req per user per day",
        "request/user/ngay",
        "so request/nguoi dung/ngay",
        "so giao dich/nguoi dung/ngay",
    ],
    "peak_factor": ["peak factor", "he so cao diem", "he so peak"],
    "write_ratio": ["write ratio", "ty le ghi"],
    "record_size_kb": [
        "record size",
        "record size kb",
        "kich thuoc ban ghi",
        "kich thuoc ban ghi (kb)",
    ],
    "retention_days": [
        "retention",
        "retention days",
        "thoi gian luu tru",
        "so ngay luu tru",
    ],
    "replication_factor": [
        "replication",
        "replication factor",
        "he so nhan ban",
        "so ban sao",
    ],
    "growth_rate_yearly": [
        "growth rate",
        "tang truong/nam",
        "toc do tang truong",
        "ty le tang truong nam",
    ],
    "tps_per_core": ["tps per core", "tps/core", "nang luc xu ly/core"],
    "instances": ["instances", "so instance", "so node", "so node ung dung"],
    "ram_per_instance_gb": [
        "ram per instance",
        "ram/instance",
        "ram moi node",
        "ram/node",
    ],
    "declared_peak_tps": ["peak tps", "tps cao diem", "tps peak"],
    "declared_cpu_cores": ["total cpu", "tong cpu", "tong so core", "cpu cores"],
    "declared_ram_gb": ["total ram", "tong ram"],
    "declared_storage_gb": [
        "total storage",
        "tong dung luong",
        "dung luong luu tru",
        "storage",
    ],
}
_LOOKUP = {alias: key for key, names in ALIASES.items() for alias in names}


class SizingParam(BaseModel):
    key: str
    raw_name: str
    value: float
    unit: str = ""
    location: str = ""  # "Sheet1!B5" hoặc "table#2 row 3"


class SizingInput(BaseModel):
    source: str
    params: dict[str, SizingParam] = Field(default_factory=dict)
    unmapped: list[dict] = Field(default_factory=list)
    raw_tables_md: list[str] = Field(default_factory=list)

    def values(self) -> dict[str, float]:
        return {k: p.value for k, p in self.params.items()}


def parse_sizing(path: str | Path) -> SizingInput:
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix in {".xlsx", ".xlsm"}:
        tables = _xlsx_tables(path)
    elif suffix == ".docx":
        tables = _docx_tables(path)
    else:
        raise ValueError(f"Định dạng sizing không hỗ trợ: {suffix}")

    result = SizingInput(source=str(path))
    for table_name, rows in tables:
        result.raw_tables_md.append(f"**{table_name}**\n" + table_to_markdown(rows))
        for i, row in enumerate(rows, start=1):
            _ingest_row(result, row, f"{table_name}!row{i}")
    return result


def _ingest_row(result: SizingInput, row: list[str], location: str) -> None:
    cells = [c.strip() for c in row]
    if len(cells) < 2 or not cells[0]:
        return
    name = cells[0]
    value = next((v for v in (_to_number(c) for c in cells[1:]) if v is not None), None)
    if value is None:
        return
    unit = next((c for c in cells[2:] if c and _to_number(c) is None), "")
    key = _match_key(name)
    if key and key not in result.params:
        result.params[key] = SizingParam(
            key=key, raw_name=name, value=value, unit=unit, location=location
        )
    elif not key:
        result.unmapped.append(
            {"name": name, "value": value, "unit": unit, "location": location}
        )


def _match_key(name: str) -> str | None:
    n = re.sub(r"\s*\(.*?\)\s*", " ", normalize(name)).strip()
    if n in _LOOKUP:
        return _LOOKUP[n]
    # fallback: alias dài nhất xuất hiện trong tên
    hits = [(len(a), k) for a, k in _LOOKUP.items() if len(a) > 3 and a in n]
    return max(hits)[1] if hits else None


def _to_number(s: str) -> float | None:
    s = str(s).strip().replace(" ", "")
    if not s:
        return None
    pct = s.endswith("%")
    s = s.rstrip("%")
    # chấp nhận cả 1,234.5 và 1.234,5
    if "," in s and "." in s:
        s = (
            s.replace(".", "").replace(",", ".")
            if s.rfind(",") > s.rfind(".")
            else s.replace(",", "")
        )
    elif "," in s:
        s = s.replace(",", "." if len(s.split(",")[-1]) != 3 else "")
    try:
        v = float(s)
    except ValueError:
        return None
    return v / 100 if pct else v


def _xlsx_tables(path: Path) -> list[tuple[str, list[list[str]]]]:
    from openpyxl import load_workbook

    wb = load_workbook(
        str(path), data_only=True, read_only=True
    )  # data_only: lấy giá trị đã tính của công thức
    out = []
    for ws in wb.worksheets:
        rows = [
            ["" if v is None else str(v) for v in r]
            for r in ws.iter_rows(values_only=True)
        ]
        rows = [r for r in rows if any(c.strip() for c in r)]
        if rows:
            out.append((ws.title, rows))
    return out


def _docx_tables(path: Path) -> list[tuple[str, list[list[str]]]]:
    from docx import Document

    doc = Document(str(path))
    return [
        (f"table#{i}", [[c.text for c in r.cells] for r in t.rows])
        for i, t in enumerate(doc.tables, 1)
    ]
