"""AI giả (B5 `anthropic_api`), test offline: POST /v1/messages.

Trả lời cố định theo prompt của UrdAuditAgent, không đánh giá tài liệu: chỉ kiểm giao
thức, gateway, canary, KHÔNG đo chất lượng chấm.

    python fake_anthropic.py --port 8399 --delay 2

Thiếu `x-api-key` hoặc khoá bắt đầu bằng `sai` -> 401; khoá `sk-cham-<giây>` -> mỗi lời
gọi mất chừng đó giây.
`server.requests` giữ lại khoá và thân đã nhận.
"""

from __future__ import annotations

import argparse
import json
import re
from typing import Any

from skillops.a2a.testing import FakeMessagesApi, message_text

ASKED = re.compile(r"Chấm đúng \d+ rule: ([^.]+)\.")


def item(rule_id: str, n: int) -> dict[str, Any]:
    """Câu trả lời cho một rule: cứ ba rule có một Không đạt."""
    fail = n % 3 == 2
    return {
        "rule_id": rule_id,
        "verdict": "Không đạt" if fail else "Đạt",
        "reason": "Câu trả lời giả để kiểm giao thức",
        "evidence": "Mục Phạm vi, Bảng 1; liên hệ hotro@example.com",
        "fix_request": "Bổ sung nội dung còn thiếu" if fail else "",
        "red_flags_found": [],
        "structured_claim": None,
        "confidence": 0.9,
    }


def reply(prompt: str) -> str:
    """Câu trả lời JSON cho một prompt của UrdAuditAgent."""
    if asked := ASKED.search(prompt):
        ids = [i.strip() for i in asked.group(1).split(",")]
        return json.dumps([item(i, n) for n, i in enumerate(ids)], ensure_ascii=False)
    if "Ánh xạ truy vết" not in prompt:
        return '{"items": []}'  # agent khác (agent-urd-sample)
    goals = re.findall(r"^(G\d+):", prompt, re.M)
    return json.dumps({"goals": {g: ["R1"] for g in goals}, "steps_without": []})


class FakeAnthropic(FakeMessagesApi):
    """Server HTTP giả của urd-audit; `delay` giây cho mỗi lời gọi."""

    def reply(self, body: dict[str, Any]) -> str:
        """Câu trả lời cho message cuối của lời gọi."""
        return reply(message_text(body["messages"][-1]["content"]))


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--port", type=int, default=8399)
    ap.add_argument("--delay", type=float, default=0)
    args = ap.parse_args()
    print(f"Anthropic giả: http://127.0.0.1:{args.port}", flush=True)
    FakeAnthropic(args.port, args.delay).server.serve_forever()
