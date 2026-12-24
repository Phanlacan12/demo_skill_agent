"""Các node của graph: preprocess (deterministic) -> {sad, lld, sizing, cross_doc}_agent
-> aggregate.

Mỗi tiêu chí trong checklist có đúng một CriterionResult:
- method section_present / sizing: preprocess kết luận bằng code.
- method llm: agent của tài liệu tương ứng đánh giá theo batch, code kiểm chứng
  (src/checklist/assess.py).
"""

from __future__ import annotations

import logging
import operator
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Annotated, Any, Literal, TypedDict

from langchain_core.messages import HumanMessage
from pydantic import BaseModel
from src.agents import prompts
from src.agents.llm import (
    aux_model,
    cache_enabled,
    get_aux_llm,
    get_llm,
    get_vision_llm,
    system_message,
    user_message,
    vision_model,
)
from src.checklist.assess import agent_failed, finalize
from src.checklist.compliance import compute_score
from src.checklist.deterministic import check_section, check_sizing
from src.checklist.evidence import DocIndex
from src.checklist.models import Criterion, get_checklist
from src.config import get_settings
from src.parsers.doc_parser import DocTree
from src.parsers.sizing_parser import SizingInput
from src.retrieval.cache import JsonCache, content_key
from src.retrieval.figures import describe_figures
from src.retrieval.llm_router import llm_route
from src.retrieval.notes import DocNotes, build_notes
from src.retrieval.router import Batch, Route, SectionIndex, plan_batches
from src.schemas.audit import (
    FLAG_INPUT_INCOMPLETE,
    FLAG_KEYWORD_FOUND,
    Assessment,
    AssessmentList,
    AuditReport,
    CriterionResult,
    LLMUsage,
    SizingResult,
    Status,
)
from src.validators.sizing_calc import recalc_sizing
from src.waivers.apply import apply_waivers
from src.waivers.models import WaiverFile

log = logging.getLogger(__name__)

# tài liệu dạng văn bản (DocTree) trong state, theo đúng tên khoá của AuditState
TreeKind = Literal["sad", "lld"]
_TREE_KINDS: tuple[TreeKind, ...] = ("sad", "lld")

_STATE_KEY = {"sad": "sad", "lld": "lld", "sizing": "sizing_input"}


class AuditState(TypedDict, total=False):
    # input
    run_id: str
    project_name: str
    period: str
    input_files: dict[str, str]
    use_llm: bool
    prompt_version: str | None
    checklist_version: str | None
    agent_prompt_hashes: dict[str, str]
    code_version: str | None
    sad: DocTree | None
    lld: DocTree | None
    sizing_input: SizingInput | None
    # ngoại lệ và đợt chính thức trước của dự án (projects/<id>/); chỉ dùng ở aggregate,
    # không vào prompt
    waivers: WaiverFile | None
    previous_audit: dict | None
    # deterministic layer
    sizing_result: SizingResult | None
    # reducer operator.add: các nhánh song song cùng append vào đây
    results: Annotated[list[CriterionResult], operator.add]
    # bản ghi từng lần gọi LLM (prompt, phản hồi thô, token, latency) ->
    # runs/<id>/llm_calls/
    llm_calls: Annotated[list[dict], operator.add]
    # tài liệu dài (index_docs): tóm tắt + sự kiện theo section, section do model phụ
    # chọn cho tiêu chí route yếu
    doc_notes: dict[str, DocNotes]
    llm_picks: dict[str, dict[str, list[int]]]
    # dùng lại câu trả lời LLM đã lưu khi (tiêu chí, prompt, model, nội dung đầu vào)
    # không đổi
    use_result_cache: bool
    reused: Annotated[list[str], operator.add]
    figure_stats: dict[
        str, dict
    ]  # read_figures: số hình đọc mới / dùng lại / bỏ qua / lỗi theo tài liệu
    # output
    report: AuditReport


# ---------------------------------------------------------------- helpers


def provided_docs(state: AuditState) -> set[str]:
    return {d for d, k in _STATE_KEY.items() if state.get(k)}


def _doc_tree(state: AuditState, kind: str) -> DocTree | None:
    """DocTree của SAD/LLD trong state; loại khác (sizing, cross) không có DocTree ->
    None."""
    if kind == "sad":
        return state.get("sad")
    if kind == "lld":
        return state.get("lld")
    return None


def _indexes(state: AuditState) -> dict[str, DocIndex]:
    idx: dict[str, DocIndex] = {
        k: DocIndex.from_tree(k, doc) for k in _TREE_KINDS if (doc := state.get(k))
    }
    if inp := state.get("sizing_input"):
        idx["sizing"] = DocIndex.from_sizing(inp)
    return idx


def _invoke_logged(
    state: AuditState,
    agent: str,
    system: str,
    user: str | tuple[str, str] | HumanMessage,
    schema: type[BaseModel] | None = None,
    role: str = "main",
) -> tuple[Any, dict]:
    """Gọi LLM và trả về (kết quả, bản ghi call). Không raise: lỗi được ghi vào
    record["error"].

    `user` là chuỗi, hoặc (phần ổn định – tài liệu, phần thay đổi – tiêu chí) để cache
    được phần tài liệu. `user` cũng có thể là HumanMessage dựng sẵn (VD có ảnh).
    `role`: main (thẩm định) | aux (model phụ rẻ: đọc lướt, chọn section) | vision (đọc
    hình).
    """
    s = get_settings()
    llm = {"aux": get_aux_llm, "vision": get_vision_llm}.get(role, get_llm)()
    model = {"aux": aux_model, "vision": vision_model}.get(role, lambda: s.llm_model)()
    effort = {"aux": s.aux_llm_effort, "vision": s.vision_llm_effort}.get(
        role, s.llm_effort
    )
    rec: dict = {
        "agent": agent,
        "prompt_version": state.get("prompt_version"),
        "prompt_hash": state.get("agent_prompt_hashes", {}).get(agent.split("#")[0]),
        "model": f"{s.llm_provider}:{model}",
        "provider": s.llm_provider,
        "effort": effort,
        "temperature": s.llm_temperature if s.llm_provider == "openai" else None,
        "started_at": datetime.now().isoformat(timespec="seconds"),
        "latency_s": None,
        "usage": None,
        "error": None,
        "system": system,
        "user": _user_text(user),
        "raw_response": None,
        "parsed": None,
    }
    if isinstance(user, HumanMessage):
        human = user
    else:
        human = HumanMessage(user) if isinstance(user, str) else user_message(*user)
    messages = [system_message(system), human]
    result = None
    t0 = time.perf_counter()
    try:
        if schema is not None:
            # json_schema = structured outputs (output_config.format). Không dùng
            # function_calling: nó ép tool_choice, Claude Opus 5.5 / Sonnet 5.5 trả 400.
            out = llm.with_structured_output(
                schema, include_raw=True, method="json_schema"
            ).invoke(messages)
            if not isinstance(out, dict):  # include_raw=True: luôn là dict
                raise TypeError(f"structured output không phải dict: {type(out)}")
            raw, result = out["raw"], out["parsed"]
            if out.get("parsing_error"):
                rec["error"] = f"parsing_error: {out['parsing_error']}"
        else:
            raw = llm.invoke(messages)
            result = raw.content
        rec["raw_response"] = {
            "content": raw.content,
            "tool_calls": getattr(raw, "tool_calls", None),
            "response_metadata": getattr(raw, "response_metadata", None),
        }
        rec["usage"] = getattr(raw, "usage_metadata", None)
    except Exception as e:
        log.exception("%s: LLM call failed", agent)
        rec["error"] = f"{type(e).__name__}: {e}"
    rec["latency_s"] = round(time.perf_counter() - t0, 2)
    if isinstance(result, BaseModel):
        rec["parsed"] = result.model_dump(mode="json")
    return result, rec


def _user_text(user) -> str:
    """Nội dung user để ghi log; ảnh thay bằng dòng mô tả (không ghi base64 vào
    llm_calls)."""
    if isinstance(user, str):
        return user
    if isinstance(user, tuple):
        return "\n\n".join(user)
    return "\n\n".join(
        b.get("text", "") if b.get("type") == "text" else f"[{b.get('type')}: ảnh]"
        for b in user.content
        if isinstance(b, dict)
    )


def _hints(criteria: list[Criterion], indexes: dict[str, DocIndex]) -> str:
    lines = []
    for c in criteria:
        docs = c.compare if c.document == "cross" else [c.document]
        found = [
            f"'{kw}' ({d}: {', '.join(locs)})"
            for d in docs
            if d in indexes
            for kw, locs in indexes[d].keyword_hits(c.keywords).items()
        ]
        lines.append(
            f"- {c.id}: "
            + ("; ".join(found[:4]) if found else "không thấy từ khoá nào")
        )
    return "\n".join(lines) or "(không có)"


def _assess_batch(
    state: AuditState,
    agent: str,
    name: str,
    batch: Batch,
    stable: str,
    routed: dict[str, SectionIndex],
    indexes: dict[str, DocIndex],
) -> tuple[list[CriterionResult], dict]:
    criteria = batch.criteria
    tpl_name, _ = prompts.AGENT_PROMPTS[agent]
    system = getattr(prompts, tpl_name).format(common=prompts.COMMON_RULES)
    doc = prompts.DOC_TEMPLATE.format(
        project_name=state.get("project_name", ""), content=stable
    )
    selected = "".join(
        (
            "## Các section được chọn – "
            f"{k.upper()}\n{routed[k].render_units(sorted(u))}\n\n"
        )
        for k, u in batch.units.items()
        if k in routed and u
    )
    task = prompts.TASK_TEMPLATE.format(
        selected=selected,
        criteria=prompts.render_criteria(criteria),
        hints=_hints(criteria, indexes),
        criterion_ids=", ".join(c.id for c in criteria),
    )
    out, rec = _invoke_logged(state, name, system, (doc, task), AssessmentList)
    if batch.units:
        rec["sections"] = {
            k: [routed[k].units[i].path for i in sorted(u)]
            for k, u in batch.units.items()
        }
    if out is None:
        return agent_failed(criteria, rec["error"] or "không có kết quả"), rec
    results, dropped = finalize(criteria, out.results, indexes)
    rec["dropped_criteria"] = dropped  # mã tiêu chí LLM tự thêm, bị loại
    rec["downgraded"] = {r.criterion_id: r.flags for r in results if r.flags}
    return results, rec


# agent -> các phần tài liệu trong prompt (tiêu đề phần, loại tài liệu)
_LAYOUT: dict[str, list[tuple[str | None, str]]] = {
    "sad": [(None, "sad")],
    "lld": [(None, "lld")],
    "sizing": [(None, "sizing")],
    "cross": [("## SAD", "sad"), ("## LLD", "lld"), ("## SIZING", "sizing")],
}


def _routing_index(state: AuditState, kind: str) -> SectionIndex | None:
    """Index để định tuyến nếu tài liệu vượt max_doc_chars và bật định tuyến; None = gửi
    nguyên văn."""
    doc = _doc_tree(state, kind)
    s = get_settings()
    if not doc or not s.routing or not doc.render(s.max_doc_chars)[1]:
        return None
    return SectionIndex(doc)


def _doc_part(
    state: AuditState, agent: str, kind: str, idx: SectionIndex | None
) -> str:
    if kind == "sizing":
        return _sizing_md(state)
    doc = _doc_tree(state, kind)
    if idx is None or doc is None:
        return _doc_md(doc)
    s = get_settings()
    notes = (state.get("doc_notes") or {}).get(kind)
    head = f"**Tiêu đề tài liệu:** {doc.title}\n\n" if doc.title else ""
    text = (
        f"{head}Tài liệu dài ({sum(len(u.text) for u in idx.units):,} ký tự, "
        f"{idx.n} section): mỗi lượt chỉ đưa "
        'các section liên quan tới tiêu chí của lượt đó, ở mục "Các section được '
        f'chọn – {kind.upper()}" '
        "phía dưới. Mục lục đầy "
        f"đủ:\n\n{idx.toc(s.toc_max_chars, notes.summaries if notes else None)}"
    )
    if agent == "cross" and notes and notes.facts:
        text += (
            f"\n\n### Bảng sự kiện {kind.upper()} (trích tự động từ toàn bộ tài "
            "liệu; trích dẫn đã kiểm chứng "
            "nguyên văn, có thể dùng làm "
            f"evidence)\n{notes.fact_sheet(s.facts_max_chars)}"
        )
    return text


def _run_reviewer(state: AuditState, agent: str) -> dict:
    """Đánh giá các tiêu chí method=llm của `agent` theo batch, mỗi batch một lời gọi
    LLM.

    Tài liệu vừa giới hạn: gửi nguyên văn, chung cho mọi batch. Tài liệu dài: mỗi batch
    chỉ nhận các section được định tuyến cho tiêu chí của nó (src/retrieval/router.py),
    phần chung chỉ còn mục lục. Có prompt cache: batch đầu chạy trước để ghi phần chung
    vào cache, các batch còn lại chạy song song và đọc cache (gọi song song ngay từ đầu
    thì không batch nào kịp đọc cache)."""
    present = provided_docs(state)
    criteria = [
        c
        for c in get_checklist().for_document(agent, method="llm")
        if (all(d in present for d in c.compare) if c.compare else agent in present)
    ]
    if not criteria:
        return {}
    s = get_settings()
    size = max(1, s.checklist_batch_size)
    indexes = _indexes(state)
    routed = {k: idx for _, k in _LAYOUT[agent] if (idx := _routing_index(state, k))}
    stable = "\n\n".join(
        (
            f"{h}\n{_doc_part(state, agent, k, routed.get(k))}"
            if h
            else _doc_part(state, agent, k, routed.get(k))
        )
        for h, k in _LAYOUT[agent]
    )
    routes: dict[str, dict[str, Route]] = {}
    picks = state.get("llm_picks") or {}
    if routed:
        routes = {
            k: {
                c.id: idx.route(
                    c,
                    s.route_top_k,
                    s.route_criterion_chars,
                    picks.get(k, {}).get(c.id),
                )
                for c in criteria
            }
            for k, idx in routed.items()
        }

    # dùng lại câu trả lời đã lưu: chỉ gọi LLM cho tiêu chí có đầu vào/tiêu
    # chí/prompt/model thay đổi
    store = _ResultStore(state, agent, routed, routes)
    cached = store.lookup(criteria)
    results = (
        dict(
            zip(
                cached,
                finalize(
                    [c for c in criteria if c.id in cached],
                    [
                        Assessment.model_validate(e["assessment"])
                        for e in cached.values()
                    ],
                    indexes,
                )[0],
            )
        )
        if cached
        else {}
    )
    todo = [c for c in criteria if c.id not in cached]
    if routed:
        batches = (
            plan_batches(todo, routes, routed, size, s.route_batch_chars)
            if todo
            else []
        )
    else:
        batches = [Batch(todo[i : i + size], {}) for i in range(0, len(todo), size)]

    names = [
        agent if len(batches) == 1 else f"{agent}#{i}"
        for i in range(1, len(batches) + 1)
    ]
    outs = _run_batches(
        state, agent, list(zip(names, batches)), stable, routed, indexes
    )
    calls = [rec for _, rec in outs]
    for res, rec in outs:
        results.update({r.criterion_id: r for r in res})
        store.save(rec, rechecked=False)
    # kiểm chứng lại: MISSING nhưng có từ khoá ở section chưa được đọc -> cho đọc các
    # section đó
    if routed:
        read = {
            k: {c.id: b.units.get(k, set()) for b in batches for c in b.criteria}
            for k in routed
        }
        for (
            cid,
            entry,
        ) in (
            cached.items()
        ):  # dùng lại: section mà lần gọi đã lưu thực sự đưa vào prompt
            for k, idx in routed.items():
                by_path = {u.path: u.order for u in idx.units}
                read[k][cid] = {
                    by_path[p]
                    for p in (entry.get("read") or {}).get(k, [])
                    if p in by_path
                }
        eligible = [c for c in criteria if not cached.get(c.id, {}).get("rechecked")]
        recheck = _recheck_batches(
            eligible, results, routes, read, routed, size, s.route_batch_chars
        )
        names = [f"{agent}#recheck{i}" for i in range(1, len(recheck) + 1)]
        for res, rec in _run_batches(
            state, agent, list(zip(names, recheck)), stable, routed, indexes
        ):
            results.update({r.criterion_id: r for r in res})
            store.save(rec, rechecked=True)
            calls.append(rec)
    order = [c.id for c in criteria]
    return {
        "results": [results[i] for i in order if i in results],
        "llm_calls": calls,
        "reused": list(cached),
    }


class _ResultStore:
    """Câu trả lời thô của LLM (Assessment) theo khoá (tiêu chí, prompt, model, nội dung
    tiêu chí đó được đọc).

    Lưu câu trả lời thô chứ không lưu kết quả cuối: khi dùng lại vẫn chạy kiểm chứng
    trích dẫn/từ khoá trên tài liệu hiện tại. Nội dung trong khoá: tài liệu gửi nguyên
    văn -> cả tài liệu; tài liệu định tuyến -> các section của route tiêu chí đó (sửa
    section khác không làm mất kết quả)."""

    def __init__(
        self,
        state: AuditState,
        agent: str,
        routed: dict[str, SectionIndex],
        routes: dict[str, dict[str, Route]],
    ):
        s = get_settings()
        self.enabled = bool(state.get("use_result_cache"))
        self.cache = JsonCache("results")
        self.routed, self.routes = routed, routes
        tpl, _ = prompts.AGENT_PROMPTS[agent]
        self.base = content_key(
            "result",
            agent,
            s.llm_provider,
            s.llm_model,
            s.llm_effort,
            [
                getattr(prompts, n)
                for n in (
                    tpl,
                    "COMMON_RULES",
                    "DOC_TEMPLATE",
                    "TASK_TEMPLATE",
                    "CRITERION_TEMPLATE",
                )
            ],
            [
                _doc_part(state, agent, k, None)
                for _, k in _LAYOUT[agent]
                if k not in routed
            ],
        )
        self.keys: dict[str, str] = {}

    def key(self, c: Criterion) -> str:
        if c.id not in self.keys:
            inputs = {
                k: [
                    (idx.units[i].path, idx.units[i].text)
                    for i in self.routes[k][c.id].units
                ]
                for k, idx in self.routed.items()
            }
            self.keys[c.id] = content_key(self.base, c.model_dump(mode="json"), inputs)
        return self.keys[c.id]

    def lookup(self, criteria: list[Criterion]) -> dict[str, dict]:
        if not self.enabled:
            return {}
        return {
            c.id: hit
            for c in criteria
            if (hit := self.cache.get(self.key(c))) is not None
        }

    def save(self, rec: dict, rechecked: bool) -> None:
        if not self.enabled or rec.get("error") or not rec.get("parsed"):
            return
        for a in rec["parsed"].get("results", []):
            if (cid := a.get("criterion_id")) in self.keys:
                self.cache.put(
                    self.keys[cid],
                    {
                        "assessment": a,
                        "rechecked": rechecked,
                        "read": rec.get("sections", {}),
                    },
                )


def _run_batches(
    state: AuditState,
    agent: str,
    jobs: list[tuple[str, Batch]],
    stable: str,
    routed: dict[str, SectionIndex],
    indexes: dict[str, DocIndex],
) -> list:
    if not jobs:
        return []
    outs = []
    if cache_enabled() and len(jobs) > 1:
        outs.append(_assess_batch(state, agent, *jobs.pop(0), stable, routed, indexes))
    with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        outs += pool.map(
            lambda nb: _assess_batch(
                state, agent, nb[0], nb[1], stable, routed, indexes
            ),
            jobs,
        )
    return outs


def _recheck_batches(
    criteria: list[Criterion],
    results: dict[str, CriterionResult],
    routes: dict[str, dict[str, Route]],
    read: dict[str, dict[str, set[int]]],
    routed: dict[str, SectionIndex],
    size: int,
    max_chars: int,
) -> list[Batch]:
    """Tiêu chí bị hạ vì "MISSING nhưng tài liệu có từ khoá": lấy các section có điểm mà
    lượt đầu chưa đưa vào prompt (`read`: section đã có trong batch của tiêu chí, gồm cả
    section của tiêu chí khác cùng batch).
    """
    s = get_settings()
    todo: list[Criterion] = []
    extra: dict[str, dict[str, Route]] = {k: {} for k in routed}
    for c in criteria:
        r = results.get(c.id)
        if not r or FLAG_KEYWORD_FOUND not in r.flags:
            continue
        found = False
        for k, idx in routed.items():
            route = routes[k][c.id]
            seen = read[k].get(c.id, set())
            unread = sorted(
                (i for i in route.scores if i not in seen),
                key=lambda i: -route.scores[i],
            )
            units: list[int] = []
            used = 0
            for i in unread:
                if used + idx.units[i].chars > s.route_criterion_chars and units:
                    break
                units.append(i)
                used += idx.units[i].chars
            if units:  # đọc lại cả route ban đầu để LLM kết luận trên đủ ngữ cảnh
                both = set(route.units) | set(units)
                extra[k][c.id] = Route(
                    c.id, sorted(both), route.scores, idx.chars_of(both)
                )
                found = True
        if found:
            todo.append(c)
    return plan_batches(todo, extra, routed, size, max_chars) if todo else []


def _doc_md(doc: DocTree | None) -> str:
    if not doc:
        return "(không cung cấp)"
    head = f"**Tiêu đề tài liệu:** {doc.title}\n\n" if doc.title else ""
    return head + doc.to_markdown(get_settings().max_doc_chars)


def input_warnings(state: AuditState) -> dict[str, list[str]]:
    """Tài liệu -> các vấn đề làm thiếu nội dung đầu vào (parser đọc không đủ, bị cắt vì
    quá dài).

    Tài liệu có cảnh báo thì không tin được kết luận "không đề cập" (MISSING) trên tài
    liệu đó.
    """
    out: dict[str, list[str]] = {}
    max_chars = get_settings().max_doc_chars
    for kind in _TREE_KINDS:
        if not (doc := state.get(kind)):
            continue
        warns = list(doc.parse_report.warnings) if doc.parse_report else []
        _, omitted = doc.render(max_chars) if state.get("use_llm") else ("", [])
        if omitted and not get_settings().routing:
            warns.append(
                f"Tài liệu vượt giới hạn {max_chars:,} ký tự: {len(omitted)} "
                "section không được đưa cho "
                f"LLM đọc (từ '{omitted[0]}')."
            )
        if warns:
            out[kind] = warns
    return out


def input_notes(state: AuditState) -> dict[str, list[str]]:
    s = get_settings()
    out: dict[str, list[str]] = {}
    for k in _TREE_KINDS:
        if not (doc := state.get(k)):
            continue
        notes = list(doc.parse_report.notes) if doc.parse_report else []
        notes += _figure_notes(state, k, doc)
        if state.get("use_llm") and s.routing and doc.render(s.max_doc_chars)[1]:
            notes.append(
                f"Tài liệu vượt {s.max_doc_chars:,} ký tự nên được định tuyến: "
                "mỗi tiêu chí chỉ đọc các "
                "section liên quan và mục lục (danh sách section từng lượt: "
                "llm_calls/*.json, trường "
                "`sections`)."
            )
            if dn := (state.get("doc_notes") or {}).get(k):
                n_picks = len(
                    [v for v in (state.get("llm_picks") or {}).get(k, {}).values() if v]
                )
                notes.append(
                    f"Đọc lướt bằng {aux_model()}: {dn.read_sections} section đọc "
                    f"mới, {dn.cached_sections} "
                    f"dùng lại; {len(dn.facts)} sự kiện ({dn.unverified_facts} bị "
                    "bỏ vì trích dẫn không "
                    f"khớp); {n_picks} tiêu chí được model phụ chọn thêm section."
                )
        if notes:
            out[k] = notes
    return out


def _figure_notes(state: AuditState, kind: str, doc: DocTree) -> list[str]:
    if not doc.figures:
        return []
    s = get_settings()
    done = [f for f in doc.figures if f.status == "described"]
    skipped = [f for f in doc.figures if f.status == "skipped"]
    pending = [f for f in doc.figures if f.status == "pending"]
    out = []
    if st := (state.get("figure_stats") or {}).get(kind):
        out.append(
            (
                f"Đọc hình bằng {vision_model()}: {st['described']} hình đọc mới, "
                f"{st['cached']} dùng lại"
            )
            + (f", {st['failed']} lỗi" if st["failed"] else "")
            + ". Bằng chứng lấy từ hình có cờ "
            "`evidence_from_figure`: cần đối chiếu hình gốc."
        )
    converted: dict[str, int] = {}
    for f in doc.figures:
        if f.source_type:
            label = (
                f"{f.source_type.split('/')[-1].replace('x-', '').upper()} bằng "
                f"{f.converted_by}"
            )
            converted[label] = converted.get(label, 0) + 1
    if converted:
        out.append(
            "Đã chuyển sang PNG để đọc: "
            + "; ".join(f"{k} ({n})" for k, n in converted.items())
            + "."
        )
    if done:
        kinds: dict[str, int] = {}
        for f in done:
            kinds[f.kind] = kinds.get(f.kind, 0) + 1
        out.append(
            "Loại hình đã đọc: "
            + ", ".join(f"{k} ({n})" for k, n in sorted(kinds.items()))
            + "."
        )
    if skipped:
        reasons: dict[str, int] = {}
        for f in skipped:
            reasons[f.skip_reason] = reasons.get(f.skip_reason, 0) + 1
        out.append(
            "Hình không đọc: "
            + "; ".join(f"{r} ({n})" for r, n in reasons.items())
            + "."
        )
    if pending:
        why = (
            "không dùng LLM"
            if not state.get("use_llm")
            else (
                "provider claude_cli không gửi được ảnh"
                if s.llm_provider == "claude_cli"
                else "tắt FIGURES" if not s.figures else "lỗi khi đọc"
            )
        )
        out.append(f"{len(pending)} hình chưa đọc nội dung ({why}).")
    return out


def _distrust_missing(
    results: list[CriterionResult], warnings: dict[str, list[str]]
) -> list[CriterionResult]:
    """MISSING trên tài liệu có đầu vào không đầy đủ -> NEEDS_REVIEW: có thể nội dung
    nằm ở phần không đọc được."""
    if not warnings:
        return results
    checklist = get_checklist()
    out = []
    for r in results:
        c = checklist.get(r.criterion_id)
        docs = c.compare if c and r.document == "cross" else [r.document]
        bad = [d for d in docs if d in warnings]
        if r.status == Status.MISSING and bad:
            note = (
                f"[Kiểm chứng] Đầu vào {', '.join(d.upper() for d in bad)} không "
                "đầy đủ (xem cảnh báo dữ liệu "
                "đầu vào) nên không kết luận được là tài liệu không đề cập."
            )
            r = r.model_copy(
                update={
                    "status": Status.NEEDS_REVIEW,
                    "recommendation": None,
                    "flags": [*r.flags, FLAG_INPUT_INCOMPLETE],
                    "reason": f"{r.reason} {note}".strip(),
                }
            )
        out.append(r)
    return out


def _sizing_md(state: AuditState) -> str:
    inp, res = state.get("sizing_input"), state.get("sizing_result")
    if not inp:
        return "(không cung cấp)"
    parts = ["### Bảng gốc", *inp.raw_tables_md]
    if res:
        parts += [
            "### Kết quả tính lại (do code tính – KHÔNG trích làm evidence)",
            res.model_dump_json(indent=1),
        ]
    return "\n\n".join(parts)


# ---------------------------------------------------------------- nodes


def read_figures(state: AuditState) -> dict:
    """Đọc hình trong SAD/LLD bằng model vision, chèn mô tả vào text section (cache theo
    hash ảnh).

    Chạy đầu tiên để mọi bước sau (kiểm tra section, định tuyến, đọc lướt, thẩm định)
    đều thấy nội dung sơ đồ.
    """
    s = get_settings()
    if not (state.get("use_llm") and s.figures) or s.llm_provider == "claude_cli":
        return {}
    out: dict = {"llm_calls": [], "figure_stats": {}}

    def invoke(name, system, user, schema):
        return _invoke_logged(state, name, system, user, schema, role="vision")

    for kind in _TREE_KINDS:
        doc = state.get(kind)
        if not doc or not any(f.status == "pending" for f in doc.figures):
            continue
        out[kind], calls, stats = describe_figures(
            kind,
            doc,
            invoke,
            system=prompts.FIGURE_AGENT,
            model=vision_model(),
            prompt_hash=content_key(prompts.FIGURE_AGENT),
            max_bytes=s.max_image_bytes,
            max_count=s.figures_max_per_doc,
        )
        out["llm_calls"] += calls
        out["figure_stats"][kind] = stats
    return out


def index_docs(state: AuditState) -> dict:
    """Tài liệu dài sẽ được định tuyến: đọc lướt bằng model phụ (tóm tắt + sự kiện,
    cache theo section) và chọn section qua mục lục cho tiêu chí mà code định tuyến yếu.
    Tài liệu vừa giới hạn: không làm gì.
    """
    s = get_settings()
    if not (state.get("use_llm") and s.routing):
        return {}
    present = provided_docs(state)
    notes: dict[str, DocNotes] = {}
    picks: dict[str, dict[str, list[int]]] = {}
    calls: list[dict] = []

    def invoke(name, system, user, schema):
        return _invoke_logged(state, name, system, user, schema, role="aux")

    for kind in _TREE_KINDS:
        if (idx := _routing_index(state, kind)) is None:
            continue
        doc_index = DocIndex.from_tree(kind, idx.tree)
        notes[kind], recs = build_notes(
            kind,
            idx,
            doc_index,
            invoke,
            system=prompts.NOTES_AGENT,
            model=aux_model(),
            chunk_chars=s.notes_chunk_chars,
            prompt_hash=content_key(prompts.NOTES_AGENT),
        )
        calls += recs
        if not s.llm_router:
            continue
        crit = [
            c
            for c in get_checklist().criteria
            if c.method == "llm"
            and (c.document == kind or (c.document == "cross" and kind in c.compare))
            and (
                all(d in present for d in c.compare)
                if c.compare
                else c.document in present
            )
        ]
        weak = [
            c
            for c in crit
            if not idx.route(c, s.route_top_k, s.route_criterion_chars).strong
        ]
        picks[kind], recs = llm_route(
            kind,
            weak,
            idx,
            notes[kind],
            invoke,
            system=prompts.ROUTER_AGENT,
            model=aux_model(),
            toc_chars=s.router_toc_chars,
            prompt_hash=content_key(prompts.ROUTER_AGENT),
        )
        calls += recs
    return {"doc_notes": notes, "llm_picks": picks, "llm_calls": calls}


def preprocess(state: AuditState) -> dict:
    """Lớp deterministic: chạy trước mọi LLM call."""
    checklist, s = get_checklist(), get_settings()
    results: list[CriterionResult] = []
    for kind in _TREE_KINDS:
        if doc := state.get(kind):
            results += [
                check_section(c, doc, kind)
                for c in checklist.for_document(kind, "section_present")
            ]
    sizing_result = None
    if inp := state.get("sizing_input"):
        sizing_result = recalc_sizing(inp, s.sizing)
        results += [
            check_sizing(c, inp, sizing_result, s.sizing)
            for c in checklist.for_document("sizing", "sizing")
        ]
    return {"results": results, "sizing_result": sizing_result}


def sad_agent(state: AuditState) -> dict:
    if not (state.get("use_llm") and state.get("sad")):
        return {}
    return _run_reviewer(state, "sad")


def lld_agent(state: AuditState) -> dict:
    if not (state.get("use_llm") and state.get("lld")):
        return {}
    return _run_reviewer(state, "lld")


def sizing_agent(state: AuditState) -> dict:
    if not (state.get("use_llm") and state.get("sizing_input")):
        return {}
    return _run_reviewer(state, "sizing")


def cross_doc_agent(state: AuditState) -> dict:
    if not state.get("use_llm") or len(provided_docs(state)) < 2:
        return {}
    return _run_reviewer(state, "cross")


def aggregate(state: AuditState) -> dict:
    """Fan-in: sắp kết quả theo thứ tự checklist, áp ngoại lệ của dự án, tính verdict,
    viết tóm tắt."""
    order = get_checklist().order()
    results = sorted(
        state.get("results", []), key=lambda r: order.get(r.criterion_id, len(order))
    )
    warnings = input_warnings(state)
    results = _distrust_missing(results, warnings)
    assessed = {r.criterion_id for r in results}
    follow_up = None
    if state.get("waivers") is not None or state.get("previous_audit"):
        follow_up = apply_waivers(
            results,
            state.get("waivers") or WaiverFile(project_id=state["project_name"]),
            state["period"],
            get_checklist(),
            state.get("previous_audit"),
        )

    s = get_settings()
    report = AuditReport(
        run_id=state["run_id"],
        project_name=state["project_name"],
        period=state["period"],
        model=f"{s.llm_provider}:{s.llm_model}" if state.get("use_llm") else None,
        prompt_version=state.get("prompt_version"),
        agent_prompt_hashes=state.get("agent_prompt_hashes", {}),
        checklist_version=state.get("checklist_version"),
        code_version=state.get("code_version"),
        input_files=state.get("input_files", {}),
        results=results,
        not_assessed=[c.id for c in get_checklist().criteria if c.id not in assessed],
        verdict=AuditReport.compute_verdict(results),
        sizing=state.get("sizing_result"),
        follow_up=follow_up,
        input_warnings=warnings,
        input_notes=input_notes(state),
        reused_results=sorted(set(state.get("reused", []))),
    )
    report.score = compute_score(
        results,
        get_checklist(),
        report.not_assessed,
        (state.get("previous_audit") or {}).get("score"),
    )
    if not state.get("use_llm"):
        report.summary = default_summary(report)
        return {"report": report}

    summary, rec = _summarize(state, report)
    report.summary = summary
    report.llm_usage = _usage([*state.get("llm_calls", []), rec])
    return {"report": report, "llm_calls": [rec]}


def _usage(calls: list[dict]) -> LLMUsage:
    u = LLMUsage(calls=len(calls), failed_calls=sum(1 for c in calls if c.get("error")))
    for c in calls:
        usage = c.get("usage") or {}
        details = usage.get("input_token_details") or {}
        u.input_tokens += usage.get("input_tokens", 0) or 0
        u.output_tokens += usage.get("output_tokens", 0) or 0
        u.cache_read_tokens += details.get("cache_read", 0) or 0
        u.cache_creation_tokens += details.get("cache_creation", 0) or 0
        u.total_latency_s = round(u.total_latency_s + (c.get("latency_s") or 0), 2)
    return u


def default_summary(r: AuditReport) -> str:
    st, sev = r.count_by_status(), r.count_defects_by_severity()
    text = (
        f"Kết luận: {r.verdict}. Đã đánh giá {len(r.results)} tiêu chí: "
        f"{st['PASS']} đạt, "
        f"{st['FAIL']} không đạt, {st['MISSING']} thiếu, {st['NEEDS_REVIEW']} cần "
        "người thẩm định xem, "
        f"{st['NA']} không áp dụng. Tiêu chí không đạt theo mức độ: "
        f"critical={sev['critical']}, "
        f"high={sev['high']}, medium={sev['medium']}, low={sev['low']}."
    )
    if r.score and r.score.overall.score is not None:
        text += (
            f" Điểm tuân thủ (tham khảo) {r.score.overall.score:.0%}, độ phủ "
            f"{r.score.overall.coverage:.0%}."
        )
    if r.review and r.review.finalized_by:
        text += (
            f" Đã chốt sau duyệt bởi {r.review.finalized_by}: "
            f"{len(r.review.overridden)} kết luận được sửa, "
            f"{len(r.review.confirmed)} được xác nhận."
        )
    if r.input_warnings:
        text += (
            " Dữ liệu đầu vào không đầy đủ "
            f"({', '.join(k.upper() for k in r.input_warnings)}): các tiêu chí "
            "MISSING trên tài liệu đó đã chuyển sang cần người thẩm định xem."
        )
    if waived := r.waived():
        text += (
            f" {len(waived)} tiêu chí không đạt đang được ngoại lệ chấp nhận có "
            "điều kiện."
        )
    if r.not_assessed:
        text += (
            f" Chưa đánh giá {len(r.not_assessed)} tiêu chí (không dùng LLM hoặc "
            "thiếu tài liệu)."
        )
    return text


def _summarize(state: AuditState, r: AuditReport) -> tuple[str, dict]:
    lines = [
        (
            f"- [{x.severity.value}] {x.criterion_id} ({x.status.value}): "
            f"{x.title} – {x.observed}"
        )
        for x in r.defects()
        if x.severity.value in ("critical", "high", "medium")
    ]
    review = [x.criterion_id for x in r.results if x.status == Status.NEEDS_REVIEW]
    waived = [
        f"- {x.criterion_id} ({x.severity.value}, ngoại lệ {x.waiver_id})"
        for x in r.waived()
    ]
    fu = r.follow_up
    head = (
        f"Kết luận: {r.verdict}\nSố lượng theo trạng thái: {r.count_by_status()}\n"
        "Tiêu chí không đạt chính:\n"
    )
    user = (
        head
        + "\n".join(lines[:40])
        + (f"\nCần người thẩm định xem: {', '.join(review)}" if review else "")
        + (
            "\nĐang được ngoại lệ chấp nhận có điều kiện:\n" + "\n".join(waived)
            if waived
            else ""
        )
        + (
            "\nNgoại lệ quá hạn: "
            + ", ".join(w.criterion_id for w in fu.by_disposition("waiver_expired"))
            if fu and fu.by_disposition("waiver_expired")
            else ""
        )
        + (
            f"\nHồi quy so với kỳ trước: {', '.join(fu.regressions)}"
            if fu and fu.regressions
            else ""
        )
        + "".join(
            f"\nCảnh báo đầu vào {k.upper()}: {' '.join(v)}"
            for k, v in r.input_warnings.items()
        )
    )
    text, rec = _invoke_logged(state, "summary", prompts.SUMMARY_AGENT, user)
    return (text if isinstance(text, str) and text else default_summary(r)), rec
