"""LLM giả cho agent đối soát (v3): trả JSON đúng schema của từng bước trong doisoat.py,
kết luận cố định theo mã yêu cầu để test so được. Chỉ kiểm đường chạy, KHÔNG đo chất
lượng chấm.

`answer(schema, prompt)` dùng chung cho FakeDoiSoatLlm (chat model LangChain, test trong
tiến trình) và server Messages API giả (fake_anthropic_doisoat.py, test qua HTTP).

    tách yêu cầu   (schema có "items")               mục "### x.y. Tên" / dòng "1. ..."
    SRS ↔ code     (schema có "contradictions")      STATUS theo mã [S-xxx], dẫn chứng
                                                      là đoạn code đầu tiên của prompt
    kiểm tra ngược (schema có "contradictions_found") giữ nguyên kết luận
    URD ↔ SRS      (schema có "results")              DOCS theo mã [U-xxx]
"""

from __future__ import annotations

import json
import re
import threading
import time
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import RunnableLambda

from skillops.a2a.testing import message_text
from skillops.claude_cli import one_chunk

USAGE = {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120}
# kết luận SRS ↔ code theo mã yêu cầu của bộ mẫu (kiem-thu/mau/srs.json)
STATUS = {
    "S-001": "Khớp",
    "S-002": "Mâu thuẫn",
    "S-003": "Khớp một phần",
    "S-006": "Mâu thuẫn",
}
DOCS = {"U-001": ("Khớp", ["S-001"]), "U-002": ("Khớp", ["S-004"])}
SNIPPET = re.compile(r"^### (\S+) \(dòng (\d+)-(\d+)\)", re.MULTILINE)


def _requirements(doc: str) -> list[dict[str, Any]]:
    """Yêu cầu trong phần tài liệu của prompt."""
    items = []
    sections = re.split(r"\n(?=###\s)", doc)
    for sec in sections:
        m = re.match(r"###\s+([\d.]+)\s+(.+)", sec.strip())
        if not m:
            continue
        body = " ".join(sec.strip().splitlines()[1:]).strip()
        first = re.split(r"(?<=\.)\s", body)[0] if body else m.group(2)
        nfr = "[NFR] " if "phản hồi" in body or "Hiệu năng" in m.group(2) else ""
        items.append(
            {
                "ref": "",
                "title": nfr + m.group(2).strip(),
                "description": body or m.group(2),
                "section": m.group(1).rstrip("."),
                "quote": first[:200],
                "keywords": re.findall(r"[A-Za-z]{4,}", body)[:6] or ["hoSo"],
            }
        )
    if items:
        return items
    for line in doc.splitlines():  # URD: danh sách đánh số
        m = re.match(r"\s*\d+\.\s+(.+)", line)
        if m:
            text = m.group(1).strip()
            items.append(
                {
                    "ref": "",
                    "title": text[:60],
                    "description": text,
                    "section": "",
                    "quote": text[:200],
                    "keywords": [],
                }
            )
    return items


def answer(schema: dict[str, Any], prompt: str) -> dict[str, Any]:
    """Câu trả lời JSON theo schema của bước."""
    props = schema.get("properties") or {}
    if "items" in props:
        doc = prompt.split("<tai_lieu>", 1)[-1].split("</tai_lieu>", 1)[0]
        return {"items": _requirements(doc)}
    if "contradictions_found" in props:
        m = re.search(r"chấm yêu cầu này là '([^']+)'", prompt)
        # (nhánh đơn của match_code và nhánh nhóm qua _old)
        return {
            "contradictions_found": [],
            "revised_status": m.group(1) if m else "Khớp",
            "reasoning": "Kiểm tra ngược giả: không thấy thêm mâu thuẫn",
        }
    if "contradictions" in props:
        found = re.search(r"<yeu_cau>\s*\[([^\]]+)\]", prompt)
        rid = found.group(1) if found else ""
        status = STATUS.get(rid, "Khớp")
        m = SNIPPET.search(prompt)
        evidence = (
            [
                {
                    "file": m.group(1),
                    "line_start": int(m.group(2)),
                    "line_end": int(m.group(3)),
                }
            ]
            if m
            else []
        )
        contradictions = (
            [
                {
                    "srs_detail": f"Chi tiết giả của {rid}",
                    "code_behavior": "Code làm khác (giả)",
                    "severity": "critical",
                }
            ]
            if status == "Mâu thuẫn"
            else []
        )
        return {
            "contradictions": contradictions,
            "status": status,
            "evidence": evidence,
            "note": f"Kết luận giả {status} cho {rid}.",
        }
    if "results" in props:
        item = ((props["results"].get("items") or {}).get("properties")) or {}
        if "contradictions" in item or "contradictions_found" in item:  # chấm theo nhóm
            block = prompt.split("<yeu_cau>", 1)[-1].split("</yeu_cau>", 1)[0]
            ids = re.findall(r"^\[([^\]]+)\]", block, re.MULTILINE)
            code = prompt.split("<ma_nguon>", 1)[-1]
            sub = {"properties": dict(item)}
            return {
                "results": [
                    {
                        "srs_id": i,
                        **answer(
                            sub,
                            f"<yeu_cau>\n[{i}] x\n</yeu_cau>\n"
                            f"{_old(prompt, i)}<ma_nguon>{code}",
                        ),
                    }
                    for i in ids
                ]
            }
        urd = prompt.split("<urd>", 1)[-1].split("</urd>", 1)[0]
        results = []
        for uid in re.findall(r"\[(U-\d+)\]", urd):
            status, ids = DOCS.get(uid, ("Thiếu", []))
            results.append(
                {
                    "urd_id": uid,
                    "status": status,
                    "srs_ids": ids,
                    "note": f"Giả: {status}",
                }
            )
        return {"results": results}
    raise ValueError(f"schema lạ: {sorted(props)}")


# Model "ẩu" (sloppy=True): lệch schema theo những kiểu model nhỏ hay mắc. Agent phải
# chạy được và cho cùng kết luận như model chuẩn.
SLOPPY_FAIL_GROUP = (
    "S-004"  # nhóm (nhiều yêu cầu) chứa mã này: model lỗi như IndexError
)


def sloppy(out: dict[str, Any]) -> dict[str, Any]:
    """Câu trả lời đúng schema -> câu trả lời ẩu
    (bỏ trường, sai kiểu, mã / trạng thái lệch)."""
    out = json.loads(json.dumps(out))
    if "items" in out:  # tách yêu cầu: bỏ section / quote, keywords là chuỗi, ref None
        for n, it in enumerate(out["items"]):
            it.pop("section", None)
            if n % 2:
                it.pop("quote", None)
            it["keywords"] = ", ".join(it.get("keywords") or [])
            it["ref"] = None
        return out
    if "results" in out and out["results"] and "status" in out["results"][0]:
        ids = [r["srs_id"] for r in out["results"]]
        if len(ids) > 1 and SLOPPY_FAIL_GROUP in ids:
            raise IndexError("list index out of range (model ẩu giả)")
        for r in out["results"]:  # chấm nhóm: mã "s1", trạng thái thường, số dòng chuỗi
            r["srs_id"] = r["srs_id"].replace("S-00", "s").replace("S-0", "s")
            r["status"] = r["status"].lower()
            r.pop("note", None)
            for e in r.get("evidence") or []:
                e["line_start"], e["line_end"] = str(e["line_start"]), str(
                    e["line_end"]
                )
            for c in r.get("contradictions") or []:
                c["severity"] = c[
                    "severity"
                ].upper()  # "CRITICAL": enum lệch hoa thường
        return out
    if "results" in out and out["results"] and "revised_status" in out["results"][0]:
        for r in out["results"]:
            r.pop("reasoning", None)
            r["srs_id"] = " " + r["srs_id"] + " "
        return out
    return out


def _old(prompt: str, rid: str) -> str:
    """Kiểm tra ngược theo nhóm: "(đã chấm: X)" của yêu cầu -> câu mà nhánh đơn đọc."""
    m = re.search(rf"\[{re.escape(rid)}\] \(đã chấm: ([^)]+)\)", prompt)
    return f"chấm yêu cầu này là '{m.group(1)}'\n" if m else ""


class FakeDoiSoatLlm(BaseChatModel):
    """Chat model giả; `stats` đếm lời gọi, `fail_with` ném lỗi ở mọi lời gọi."""

    stats: dict = {}
    delay: float = 0.0
    fail_with: Any = None
    sloppy: bool = False  # trả lệch schema (xem sloppy())
    structured: bool = True  # False: không hỗ trợ structured output, chỉ trả chữ
    max_doc: int = (
        0  # > 0: phần tài liệu dài hơn -> lỗi (như câu trả lời bị cắt ở max_tokens)
    )

    @property
    def _llm_type(self) -> str:
        """Tên loại model cho LangChain."""
        return "fake-doisoat"

    def with_structured_output(
        self, schema: Any, *, include_raw: bool = False, **kwargs: Any
    ) -> Any:
        """Như ChatAnthropic (method=json_schema): câu trả lời JSON -> dict."""
        if not self.structured:
            raise NotImplementedError("model giả không hỗ trợ structured output")
        return self.bind(schema=schema) | RunnableLambda(
            lambda m: json.loads(m.content)
        )

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        with self.stats["lock"]:
            self.stats["calls"] += 1
        time.sleep(self.delay)
        if self.fail_with is not None:
            raise self.fail_with
        prompt = "\n\n".join(
            message_text(m.content) for m in messages if m.type != "system"
        )
        schema = kwargs.get("schema")
        if (
            schema is None and "JSON Schema sau:" in prompt
        ):  # hỏi dạng chữ (không structured)
            schema = json.loads(prompt.rsplit("JSON Schema sau:", 1)[1])
        doc = prompt.split("<tai_lieu>", 1)[-1].split("</tai_lieu>", 1)[0]
        if self.max_doc and "<tai_lieu>" in prompt and len(doc) > self.max_doc:
            raise ValueError("câu trả lời bị cắt ở max_tokens (giả)")
        out = answer(schema or {}, prompt)
        if self.sloppy:
            out = sloppy(out)
        text = json.dumps(out, ensure_ascii=False)
        if kwargs.get("schema") is None:
            text = f"Kết quả như sau:\n```json\n{text}\n```"
        msg = AIMessage(
            content=text,
            usage_metadata=USAGE,
            response_metadata={"id": f"req-{time.time_ns()}"},
        )
        return ChatResult(generations=[ChatGeneration(message=msg)])

    def _stream(self, messages, stop=None, run_manager=None, **kwargs):
        """Không stream thật: một lượt như _generate, trả trong một chunk."""
        yield from one_chunk(self._generate(messages, stop, run_manager, **kwargs))

    def bind_tools(self, tools, *, tool_choice=None, **kwargs):
        """Model giả không gọi tool (pipeline của skill không dùng tool)."""
        raise NotImplementedError("model giả không hỗ trợ tool")


def fake_llm(
    delay: float = 0.0,
    fail_with: Any = None,
    sloppy: bool = False,
    structured: bool = True,
    max_doc: int = 0,
) -> FakeDoiSoatLlm:
    """FakeDoiSoatLlm mới, bộ đếm riêng."""
    stats = {"lock": threading.Lock(), "calls": 0}
    return FakeDoiSoatLlm(
        stats=stats,
        delay=delay,
        fail_with=fail_with,
        sloppy=sloppy,
        structured=structured,
        max_doc=max_doc,
    )
