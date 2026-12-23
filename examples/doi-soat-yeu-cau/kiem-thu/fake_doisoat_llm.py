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
        rid = (re.search(r"<yeu_cau>\s*\[([^\]]+)\]", prompt) or [None, ""])[1]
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
                            f"<yeu_cau>\n[{i}] x\n</yeu_cau>\n{_old(prompt, i)}<ma_nguon>{code}",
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


def _old(prompt: str, rid: str) -> str:
    """Kiểm tra ngược theo nhóm: "(đã chấm: X)" của yêu cầu -> câu mà nhánh đơn đọc."""
    m = re.search(rf"\[{re.escape(rid)}\] \(đã chấm: ([^)]+)\)", prompt)
    return f"chấm yêu cầu này là '{m.group(1)}'\n" if m else ""


class FakeDoiSoatLlm(BaseChatModel):
    """Chat model giả; `stats` đếm lời gọi, `fail_with` ném lỗi ở mọi lời gọi."""

    stats: dict = {}
    delay: float = 0.0
    fail_with: Any = None

    @property
    def _llm_type(self) -> str:
        return "fake-doisoat"

    def with_structured_output(
        self, schema: Any, *, include_raw: bool = False, **kwargs: Any
    ) -> Any:
        """Như ChatAnthropic (method=json_schema): câu trả lời JSON -> dict."""
        return self.bind(schema=schema) | RunnableLambda(
            lambda m: json.loads(m.content)
        )

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        with self.stats["lock"]:
            self.stats["calls"] += 1
        time.sleep(self.delay)
        if self.fail_with is not None:
            raise self.fail_with
        prompt = "\n\n".join(_text(m.content) for m in messages if m.type != "system")
        out = answer(kwargs.get("schema") or {}, prompt)
        msg = AIMessage(
            content=json.dumps(out, ensure_ascii=False),
            usage_metadata=USAGE,
            response_metadata={"id": f"req-{time.time_ns()}"},
        )
        return ChatResult(generations=[ChatGeneration(message=msg)])


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    return "".join(b.get("text", "") for b in content if isinstance(b, dict))


def fake_llm(delay: float = 0.0, fail_with: Any = None) -> FakeDoiSoatLlm:
    """FakeDoiSoatLlm mới, bộ đếm riêng."""
    stats = {"lock": threading.Lock(), "calls": 0}
    return FakeDoiSoatLlm(stats=stats, delay=delay, fail_with=fail_with)
