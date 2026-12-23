"""AI giả (B5 `anthropic_api`) cho agent doc-audit: POST /v1/messages, test offline qua
gateway.

Câu trả lời do fake_doc_llm.answer dựng (đúng các tiêu chí trong prompt), không đánh giá
tài
liệu: chỉ kiểm giao thức, gateway, canary, KHÔNG đo chất lượng chấm.

    python fake_anthropic_doc.py --port 8599 --delay 1

Thiếu `x-api-key` hoặc khoá bắt đầu bằng `sai` -> 401. Lời gọi có `output_config.format`
(with_structured_output method=json_schema) nhận JSON; còn lại nhận văn bản (tóm tắt).
"""

from __future__ import annotations

import argparse
import json
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from fake_doc_llm import answer


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    return "".join(b.get("text", "") for b in content if isinstance(b, dict))


class FakeAnthropic:
    """Server HTTP giả; `delay` giây cho mỗi lời gọi."""

    def __init__(self, port: int = 0, delay: float = 0) -> None:
        """port 0: cổng ngẫu nhiên."""
        self.delay = delay
        self.requests: list[dict[str, Any]] = []
        self.lock = threading.Lock()
        self.server = ThreadingHTTPServer(("127.0.0.1", port), self._handler())
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def start(self) -> FakeAnthropic:
        """Chạy nền."""
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def set_delay(self, seconds: float) -> None:
        """Đổi độ trễ của các lời gọi sau (bộ kiểm hợp đồng dùng để có task đang
        chạy).
        """
        self.delay = seconds

    def close(self) -> None:
        """Tắt server."""
        self.server.shutdown()
        self.server.server_close()

    def answer(self, headers: dict[str, str], body: dict[str, Any]) -> tuple[int, Any]:
        """(mã HTTP, thân) như Messages API."""
        key = headers.get("x-api-key", "")  # hợp đồng B5: khoá chỉ ở x-api-key
        with self.lock:
            self.requests.append(
                {
                    "key": key,
                    "authorization": headers.get("authorization"),
                    "body": body,
                }
            )
        if not key or key.startswith("sai"):
            return 401, {
                "type": "error",
                "error": {
                    "type": "authentication_error",
                    "message": "invalid x-api-key",
                },
            }
        system = _text(body.get("system") or "")
        prompt = "\n\n".join(_text(m["content"]) for m in body["messages"])
        structured = bool((body.get("output_config") or {}).get("format"))
        out = answer(system, prompt, structured)
        time.sleep(self.delay)
        return 200, {
            "id": f"msg_{uuid.uuid4().hex[:12]}",
            "type": "message",
            "role": "assistant",
            "model": body["model"],
            "content": [
                {
                    "type": "text",
                    "text": (
                        out
                        if isinstance(out, str)
                        else json.dumps(out, ensure_ascii=False)
                    ),
                }
            ],
            "stop_reason": "end_turn",
            "stop_sequence": None,
            "usage": {"input_tokens": len(prompt) // 4, "output_tokens": 100},
        }

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        """Handler gắn với server này."""
        fake = self

        class Handler(BaseHTTPRequestHandler):
            """POST /v1/messages."""

            def do_POST(self) -> None:  # noqa: N802 (tên do http.server quy định)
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

        return Handler


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--port", type=int, default=8599)
    ap.add_argument("--delay", type=float, default=0)
    args = ap.parse_args()
    print(f"Anthropic giả: http://127.0.0.1:{args.port}", flush=True)
    FakeAnthropic(args.port, args.delay).server.serve_forever()
