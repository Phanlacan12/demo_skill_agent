"""LLM giả cho agent doc-audit: trả AssessmentList hợp lệ cho đúng các tiêu chí trong
prompt.

`answer(system, prompt)` là phần dùng chung: FakeDocLlm (chat model LangChain, test
trong tiến trình)
và server Messages API giả (kiem-thu/fake_anthropic_doc.py, test qua gateway) đều gọi
nó.

Luật chọn trạng thái (cố định theo mã tiêu chí để test so được): tiêu chí cross ->
NEEDS_REVIEW;
còn lại xoay vòng PASS, FAIL, MISSING theo thứ tự trong lô. PASS / FAIL trích một câu có
thật
trong phần tài liệu của prompt, nên code kiểm chứng được trích dẫn.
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

IDS = re.compile(r"một phần tử cho mỗi tiêu chí sau: ([A-Z0-9, -]+)\.")
USAGE = {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120}


def quotes(prompt: str) -> list[str]:
    """Câu văn xuôi trong phần tài liệu của prompt (không lấy tiêu đề, bảng, tiêu
    chí).
    """
    doc = prompt.split("## Nội dung tài liệu", 1)[-1].split(
        "## Tiêu chí cần đánh giá", 1
    )[0]
    out = []
    for line in doc.splitlines():
        line = line.strip()
        if len(line) >= 30 and not line.startswith(("#", "|", "*", "-", ">")):
            out.append(line[:120])
    for cell in re.findall(r"\|\s*([^|\n]{6,60}?)\s*(?=\|)", doc):  # sizing: ô của bảng
        if not set(cell) <= set("-: "):
            out.append(cell.strip())
    return out


def assessments(prompt: str) -> dict[str, Any]:
    """AssessmentList cho các tiêu chí của lô."""
    m = IDS.search(prompt)
    ids = [i.strip() for i in m.group(1).split(",")] if m else []
    found = quotes(prompt) or ["(không có)"]
    results = []
    for n, cid in enumerate(ids):
        if cid.startswith("XDOC-"):
            status = "NEEDS_REVIEW"
        else:
            status = ("PASS", "FAIL", "MISSING")[n % 3]
        quote = found[n % len(found)]
        results.append(
            {
                "criterion_id": cid,
                "status": status,
                "observed": (
                    "Không đề cập"
                    if status == "MISSING"
                    else f"Tài liệu ghi: {quote[:80]}"
                ),
                "evidence": (
                    [] if status in ("MISSING", "NEEDS_REVIEW") else [{"quote": quote}]
                ),
                "reason": f"Kết luận giả {status} cho {cid}",
            }
        )
    return {"results": results}


def answer(system: str, prompt: str, structured: bool) -> Any:
    """dict theo schema (structured) hoặc văn bản (tóm tắt điều hành)."""
    if structured:
        return assessments(prompt)
    return (
        "Tóm tắt giả: bộ tài liệu cần bổ sung một số tiêu chí trước khi trình hội đồng."
    )


class FakeDocLlm(BaseChatModel):
    """Chat model giả; `stats` đếm lời gọi, `fail_with` ném lỗi ở mọi lời gọi, `delay`
    giây mỗi lời gọi.
    """

    stats: dict = {}
    delay: float = 0.0
    fail_with: Any = None

    @property
    def _llm_type(self) -> str:
        return "fake-doc"

    def with_structured_output(
        self, schema: Any, *, include_raw: bool = False, **kwargs: Any
    ) -> Any:
        """Như ChatAnthropic: câu trả lời JSON -> lớp pydantic của schema."""

        def parse(msg: AIMessage) -> Any:
            parsed = schema.model_validate(json.loads(msg.content))
            return (
                {"raw": msg, "parsed": parsed, "parsing_error": None}
                if include_raw
                else parsed
            )

        return self.bind(structured=True) | RunnableLambda(parse)

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        with self.stats["lock"]:
            self.stats["calls"] += 1
            self.stats["active"] += 1
            self.stats["peak"] = max(self.stats["peak"], self.stats["active"])
        try:
            time.sleep(self.delay)
            if self.fail_with is not None:
                raise self.fail_with
            text = "\n\n".join(_text(m.content) for m in messages if m.type != "system")
            out = answer("", text, bool(kwargs.get("structured")))
            content = (
                out if isinstance(out, str) else json.dumps(out, ensure_ascii=False)
            )
            msg = AIMessage(
                content=content,
                usage_metadata=USAGE,
                response_metadata={"id": f"req-{time.time_ns()}"},
            )
            return ChatResult(generations=[ChatGeneration(message=msg)])
        finally:
            with self.stats["lock"]:
                self.stats["active"] -= 1


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    return "".join(b.get("text", "") for b in content if isinstance(b, dict))


def fake_llm(delay: float = 0.0, fail_with: Any = None) -> FakeDocLlm:
    """FakeDocLlm mới, bộ đếm riêng."""
    stats = {"lock": threading.Lock(), "calls": 0, "active": 0, "peak": 0}
    return FakeDocLlm(stats=stats, delay=delay, fail_with=fail_with)
