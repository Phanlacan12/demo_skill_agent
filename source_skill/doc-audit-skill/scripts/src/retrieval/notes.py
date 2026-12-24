"""Đọc lướt tài liệu dài bằng model phụ (rẻ): tóm tắt 1 dòng cho mỗi section + sự kiện
có trích dẫn nguyên văn.

Dùng cho:
- định tuyến dự phòng: model phụ chọn section qua mục lục có tóm tắt
  (src/retrieval/llm_router.py);
- đối chiếu chéo: agent cross nhận "bảng sự kiện" (công nghệ, CSDL, thành phần, NFR...)
  của tài liệu dài thay vì chỉ thấy vài section được định tuyến.

Cache theo nội dung TỪNG section (đường dẫn + nội dung + model + prompt): tài liệu sửa
vài section thì lần chạy sau chỉ đọc lại các section đó. Trích dẫn của sự kiện được code
kiểm chứng như evidence; sự kiện không khớp nguyên văn bị bỏ.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Literal

from pydantic import BaseModel, Field
from src.checklist.evidence import DocIndex, canon
from src.retrieval.cache import JsonCache, content_key
from src.retrieval.router import SectionIndex

log = logging.getLogger(__name__)

FactCategory = Literal[
    "component",
    "technology",
    "datastore",
    "integration",
    "nfr",
    "deployment",
    "security",
    "other",
]
CATEGORY_ORDER: tuple[str, ...] = (
    "technology",
    "datastore",
    "component",
    "integration",
    "deployment",
    "nfr",
    "security",
    "other",
)
# hàm gọi LLM do nodes cung cấp: (tên lượt gọi, system, user, schema) -> (kết quả |
# None, bản ghi call)
Invoke = Callable[[str, str, str, type[BaseModel]], tuple[Any, dict]]


class FactDraft(BaseModel):
    category: FactCategory
    subject: str = Field(
        description="Đối tượng, VD 'Payment Service', 'CSDL giao dịch', 'SLA'"
    )
    value: str = Field(
        description="Giá trị/khẳng định, VD 'PostgreSQL 15', '99.95%', '3 node'"
    )
    quote: str = Field(
        description="Trích NGUYÊN VĂN đoạn ngắn trong section chứa sự kiện, "
        "tối đa 200 ký tự"
    )


class SectionNoteDraft(BaseModel):
    section_id: int
    summary: str = Field(description="Section nói về gì, tối đa 150 ký tự")
    facts: list[FactDraft] = Field(default_factory=list)


class SectionNoteList(BaseModel):
    results: list[SectionNoteDraft] = Field(default_factory=list)


class Fact(BaseModel):
    category: str
    subject: str
    value: str
    quote: str
    location: str  # do code xác định khi kiểm chứng trích dẫn


class DocNotes(BaseModel):
    summaries: dict[int, str] = Field(
        default_factory=dict
    )  # thứ tự section trong SectionIndex -> tóm tắt
    facts: list[Fact] = Field(default_factory=list)
    unverified_facts: int = 0
    cached_sections: int = 0
    read_sections: int = 0

    def fact_sheet(self, max_chars: int) -> str:
        """Bảng sự kiện theo nhóm; quá dài thì cắt từ nhóm ít quan trọng (cuối
        CATEGORY_ORDER)."""
        lines: list[str] = []
        used = 0
        for cat in CATEGORY_ORDER:
            items = [f for f in self.facts if f.category == cat]
            if not items:
                continue
            head = f"**{cat}**"
            if used + len(head) > max_chars:
                break
            lines.append(head)
            used += len(head) + 1
            for f in items:
                line = f"- {f.subject}: {f.value} — “{f.quote}” ({f.location})"
                if used + len(line) > max_chars:
                    lines.append("- …(lược bớt)")
                    return "\n".join(lines)
                lines.append(line)
                used += len(line) + 1
        return "\n".join(lines)


def build_notes(
    kind: str,
    index: SectionIndex,
    doc_index: DocIndex,
    invoke: Invoke,
    *,
    system: str,
    model: str,
    chunk_chars: int,
    prompt_hash: str = "",
) -> tuple[DocNotes, list[dict]]:
    cache = JsonCache("notes")
    keys = {
        u.order: content_key("notes", model, prompt_hash, u.path, u.text)
        for u in index.units
    }
    notes = DocNotes()
    raw: dict[int, dict] = {}
    todo = []
    for u in index.units:
        if (hit := cache.get(keys[u.order])) is not None:
            raw[u.order] = hit
            notes.cached_sections += 1
        else:
            todo.append(u.order)

    chunks = _chunks(index, todo, chunk_chars)
    calls: list[dict] = []
    if chunks:

        def run(job):
            n, ids = job
            user = _chunk_prompt(index, ids, chunk_chars)
            return ids, *invoke(f"notes#{kind}-{n}", system, user, SectionNoteList)

        with ThreadPoolExecutor(max_workers=min(4, len(chunks))) as pool:
            for ids, out, rec in pool.map(run, enumerate(chunks, start=1)):
                calls.append(rec)
                if out is None:
                    continue
                wanted = set(ids)
                for note in out.results:
                    if note.section_id in wanted and note.section_id not in raw:
                        value = note.model_dump(mode="json", exclude={"section_id"})
                        raw[note.section_id] = value
                        cache.put(keys[note.section_id], value)
                        notes.read_sections += 1

    seen: set[tuple[str, str, str]] = set()
    for order in sorted(raw):
        note = raw[order]
        if summary := (note.get("summary") or "").strip():
            notes.summaries[order] = summary[:200]
        for f in note.get("facts") or []:
            loc = doc_index.locate(f.get("quote", ""))
            if not loc:
                notes.unverified_facts += 1
                continue
            sig = (f["category"], canon(f["subject"]), canon(f["value"]))
            if sig in seen:
                continue
            seen.add(sig)
            notes.facts.append(
                Fact(
                    category=f["category"],
                    subject=f["subject"].strip(),
                    value=f["value"].strip(),
                    quote=f["quote"].strip()[:200],
                    location=loc,
                )
            )
    return notes, calls


def _chunks(index: SectionIndex, ids: list[int], chunk_chars: int) -> list[list[int]]:
    out: list[list[int]] = []
    cur: list[int] = []
    used = 0
    for i in ids:
        size = min(index.units[i].chars, chunk_chars)
        if cur and used + size > chunk_chars:
            out.append(cur)
            cur, used = [], 0
        cur.append(i)
        used += size
    if cur:
        out.append(cur)
    return out


def _chunk_prompt(index: SectionIndex, ids: list[int], chunk_chars: int) -> str:
    parts = []
    for i in ids:
        u = index.units[i]
        text = (
            u.text
            if len(u.text) <= chunk_chars
            else u.text[:chunk_chars] + "\n…[section quá dài, đã cắt]"
        )
        parts.append(f"[{i}] {u.path}\n{text or '(chỉ có tiêu đề)'}")
    return (
        "Đọc các section dưới đây và trả về `results`: mỗi section một phần tử, "
        "đúng `section_id` trong ngoặc "
        "vuông.\n\n" + "\n\n".join(parts)
    )
