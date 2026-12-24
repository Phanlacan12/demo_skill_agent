"""AI giả (B5 `anthropic_api`) cho agent đối soát: POST /v1/messages, test offline qua
HTTP (tiến trình agent, gateway).

Câu trả lời do fake_doisoat_llm.answer dựng theo schema của structured output
(`output_config.format`): chỉ kiểm giao thức, KHÔNG đo chất lượng chấm.

    python fake_anthropic_doisoat.py --port 8799 --delay 1

Thiếu `x-api-key` hoặc khoá bắt đầu bằng `sai` -> 401.
"""

from __future__ import annotations

import argparse
import json
from typing import Any

from fake_doisoat_llm import answer

from skillops.a2a.testing import FakeMessagesApi, message_text


class FakeAnthropic(FakeMessagesApi):
    """Server HTTP giả của agent đối soát; `delay` giây cho mỗi lời gọi."""

    def reply(self, body: dict[str, Any]) -> str:
        """JSON theo schema của structured output trong lời gọi."""
        fmt = (body.get("output_config") or {}).get("format") or {}
        schema = fmt.get("schema") or {}
        prompt = "\n\n".join(message_text(m["content"]) for m in body["messages"])
        return json.dumps(answer(schema, prompt), ensure_ascii=False)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--port", type=int, default=8799)
    ap.add_argument("--delay", type=float, default=0)
    args = ap.parse_args()
    print(f"Anthropic giả: http://127.0.0.1:{args.port}", flush=True)
    FakeAnthropic(args.port, args.delay).server.serve_forever()
