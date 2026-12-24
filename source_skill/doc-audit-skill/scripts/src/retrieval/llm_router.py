"""Định tuyến dự phòng: model phụ chọn section qua mục lục có tóm tắt cho các tiêu chí
mà code định tuyến yếu (không section nào chứa từ khoá của tiêu chí). Một lời gọi cho
mỗi tài liệu, kết quả cache theo nội dung.
"""

from __future__ import annotations

from pydantic import BaseModel, Field
from src.checklist.models import Criterion
from src.retrieval.cache import JsonCache, content_key
from src.retrieval.notes import DocNotes, Invoke
from src.retrieval.router import ROOT_PATH, SectionIndex

MAX_PICKS = 5


class Pick(BaseModel):
    criterion_id: str
    section_ids: list[int] = Field(
        default_factory=list, description="Tối đa 5 section; [] nếu không có"
    )


class PickList(BaseModel):
    results: list[Pick] = Field(default_factory=list)


def toc_with_summaries(
    index: SectionIndex, notes: DocNotes | None, max_chars: int
) -> str:
    lines = []
    for u in index.units:
        if u.path == ROOT_PATH:
            continue
        summary = notes.summaries.get(u.order, "") if notes else ""
        lines.append(
            f"{'  ' * (u.level - 1)}[{u.order}] {u.title}"
            + (f" — {summary}" if summary else "")
        )
    text = "\n".join(lines)
    return text if len(text) <= max_chars else text[:max_chars] + "\n…(mục lục bị cắt)"


def llm_route(
    kind: str,
    criteria: list[Criterion],
    index: SectionIndex,
    notes: DocNotes | None,
    invoke: Invoke,
    *,
    system: str,
    model: str,
    toc_chars: int,
    prompt_hash: str = "",
) -> tuple[dict[str, list[int]], list[dict]]:
    """-> (mã tiêu chí -> section được chọn, bản ghi call). Section id không hợp lệ bị
    bỏ."""
    if not criteria:
        return {}, []
    toc = toc_with_summaries(index, notes, toc_chars)
    crit = "\n".join(
        f"- {c.id} · {c.title}. Yêu cầu: {c.requirement}"
        + (f" Nên xem: {c.look_in}." if c.look_in else "")
        for c in criteria
    )
    cache = JsonCache("routes")
    key = content_key("route", model, prompt_hash, toc, crit)
    if (hit := cache.get(key)) is not None:
        return {k: v for k, v in hit.items()}, []
    user = (
        f"## Mục lục tài liệu {kind.upper()} ([id] tiêu đề — tóm "
        f"tắt)\n{toc}\n\n## Tiêu chí\n{crit}\n\n"
        "Trả về `results`: mỗi tiêu chí một phần tử."
    )
    out, rec = invoke(f"router#{kind}", system, user, PickList)
    if out is None:
        return {}, [rec]
    wanted = {c.id for c in criteria}
    picks = {
        p.criterion_id: [i for i in dict.fromkeys(p.section_ids) if 0 <= i < index.n][
            :MAX_PICKS
        ]
        for p in out.results
        if p.criterion_id in wanted
    }
    cache.put(key, picks)
    return picks, [rec]
