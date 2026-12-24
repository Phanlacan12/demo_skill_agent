"""AI giả (B5 `anthropic_api`) cho agent doc-audit: POST /v1/messages, test offline qua
gateway.

Câu trả lời do fake_doc_llm.answer dựng (đúng các tiêu chí trong prompt), không đánh giá
tài liệu: chỉ kiểm giao thức, gateway, canary, KHÔNG đo chất lượng chấm.

    python fake_anthropic_doc.py --port 8599 --delay 1

Thiếu `x-api-key` hoặc khoá bắt đầu bằng `sai` -> 401. Lời gọi có `output_config.format`
(with_structured_output method=json_schema) nhận JSON; còn lại nhận văn bản (tóm tắt).
"""

from __future__ import annotations

import argparse
import json
from typing import Any

from fake_doc_llm import answer

from skillops.a2a.testing import FakeMessagesApi, message_text


class FakeAnthropic(FakeMessagesApi):
    """Server HTTP giả của doc-audit; `delay` giây cho mỗi lời gọi."""

    def reply(self, body: dict[str, Any]) -> str:
        """AssessmentList (structured output) hoặc tóm tắt điều hành."""
        prompt = "\n\n".join(message_text(m["content"]) for m in body["messages"])
        structured = bool((body.get("output_config") or {}).get("format"))
        out = answer(prompt, structured)
        return out if isinstance(out, str) else json.dumps(out, ensure_ascii=False)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--port", type=int, default=8599)
    ap.add_argument("--delay", type=float, default=0)
    args = ap.parse_args()
    print(f"Anthropic giả: http://127.0.0.1:{args.port}", flush=True)
    FakeAnthropic(args.port, args.delay).server.serve_forever()
