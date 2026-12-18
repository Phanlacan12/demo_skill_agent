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
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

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


class FakeAnthropic:
    """Server HTTP giả; `delay` giây cho mỗi lời gọi."""

    def __init__(self, port: int = 0, delay: float = 0) -> None:
        """port 0: cổng ngẫu nhiên."""
        self.delay = delay
        self.requests: list[dict[str, Any]] = []
        self.active = 0
        self.max_active = 0
        self.lock = threading.Lock()
        self.server = ThreadingHTTPServer(("127.0.0.1", port), self._handler())
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def start(self) -> FakeAnthropic:
        """Chạy nền."""
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def set_delay(self, seconds: float) -> None:
        """Đổi độ trễ của các lời gọi sau."""
        self.delay = seconds

    def close(self) -> None:
        """Tắt server."""
        self.server.shutdown()
        self.server.server_close()

    def answer(self, headers: dict[str, str], body: dict[str, Any]) -> tuple[int, Any]:
        """(mã HTTP, thân) như Messages API."""
        key = headers.get("x-api-key", "")  # hợp đồng B5: khoá chỉ ở x-api-key
        seen = {"key": key, "authorization": headers.get("authorization")}
        with self.lock:
            self.requests.append({**seen, "body": body})
        if not key or key.startswith("sai"):
            error = {"type": "authentication_error", "message": "invalid x-api-key"}
            return 401, {"type": "error", "error": error}
        content = body["messages"][-1]["content"]
        prompt = (
            content
            if isinstance(content, str)
            else "".join(b.get("text", "") for b in content)
        )
        with self.lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        slow = re.match(r"sk-cham-([\d.]+)", key)
        time.sleep(float(slow.group(1)) if slow else self.delay)
        with self.lock:
            self.active -= 1
        return 200, {
            "id": f"msg_{uuid.uuid4().hex[:12]}",
            "type": "message",
            "role": "assistant",
            "model": body["model"],
            "content": [{"type": "text", "text": reply(prompt)}],
            "stop_reason": "end_turn",
            "stop_sequence": None,
            "usage": {"input_tokens": len(prompt) // 4, "output_tokens": 100},
        }

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        """Handler gắn với server này."""
        fake = self

        class Handler(BaseHTTPRequestHandler):
            """POST /v1/messages."""

            def serve(self) -> None:
                """Đọc thân, trả JSON."""
                size = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(size))
                headers = {k.lower(): v for k, v in self.headers.items()}
                status, data = fake.answer(headers, body)
                raw = json.dumps(data, ensure_ascii=False).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *args: Any) -> None:
                """Không in log."""

        setattr(Handler, "do_POST", Handler.serve)
        return Handler


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--port", type=int, default=8399)
    ap.add_argument("--delay", type=float, default=0)
    args = ap.parse_args()
    print(f"Anthropic giả: http://127.0.0.1:{args.port}", flush=True)
    FakeAnthropic(args.port, args.delay).server.serve_forever()
