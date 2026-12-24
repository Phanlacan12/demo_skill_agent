"""Nền tảng giả để chạy agent A2A ngoài nền tảng thật: test, smoke khi deploy, eval.

`FakePlatform` đóng vai phía nền tảng của hợp đồng:

- E1/E2: URL ký sẵn (GET trả object, PUT ghi object), trên 127.0.0.1;
- P3: webhook nhận `statusUpdate` (ghi lại để kiểm);
- dựng lệnh `ar.run.v1` từ tệp cục bộ: đặt tệp lên "S3", tính sha256, cấp khe đầu ra;
- đóng phong bì `directLlm.credential` bằng khoá công khai của agent (`DirectKey`).

Lệnh mẫu (`CommandSpec`, dùng cho smoke khi deploy và goldset eval A2A), YAML hoặc dict;
đường dẫn tương đối tính theo thư mục của tệp lệnh (hoặc `base`):

    inputs: {urd: [mau/urd.md]}            # ô input -> các tệp
    options: {che-do-ai: theo-muc}
    repositories: {PH1: mau/kho}           # thư mục -> bản chụp tar.gz (archiveV2)
    direct_llm:                            # bỏ trống: lệnh không mang kết nối AI
      provider: anthropic_api              # hoặc claude_cli
      model: claude-sonnet-5-5
      api_key_env: SMOKE_ANTHROPIC_KEY     # khoá đọc từ biến môi trường
      base_url: https://api.anthropic.com
    expect: COMPLETED                      # trạng thái cuối mong đợi
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import tarfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from skillops.a2a import RUN_SCHEMA

if TYPE_CHECKING:
    from skillops.a2a.envelope import DirectKey

TERMINAL = ("TASK_STATE_COMPLETED", "TASK_STATE_FAILED", "TASK_STATE_CANCELED")


@dataclass(frozen=True)
class CommandSpec:
    """Một lệnh mẫu (xem docstring của module)."""

    inputs: dict[str, list[Path]] = field(default_factory=dict)
    options: dict[str, Any] = field(default_factory=dict)
    repositories: dict[str, Path] = field(default_factory=dict)
    direct_llm: dict[str, Any] | None = None
    expect: str = "COMPLETED"

    KEYS = ("inputs", "options", "repositories", "direct_llm", "expect")

    @classmethod
    def load(cls, path: str | Path) -> CommandSpec:
        """Lệnh mẫu từ tệp YAML (đường dẫn tương đối theo thư mục của tệp)."""
        path = Path(path)
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return cls.from_dict(data, path.parent, str(path))

    @classmethod
    def from_dict(
        cls, data: Any, base: str | Path, where: str = "lệnh mẫu"
    ) -> CommandSpec:
        """Lệnh mẫu từ dict; đường dẫn tương đối tính theo `base`."""
        if not isinstance(data, dict):
            raise ValueError(f"{where} phải là mapping")
        if unknown := sorted(set(data) - set(cls.KEYS)):
            raise ValueError(f"{where} có khoá lạ {unknown} (hỗ trợ: {cls.KEYS})")
        root = Path(base)

        def resolve(p: Any) -> Path:
            """Đường dẫn tuyệt đối."""
            q = Path(str(p)).expanduser()
            return q if q.is_absolute() else (root / q).resolve()

        inputs = {
            str(k): [resolve(p) for p in (v if isinstance(v, list) else [v])]
            for k, v in (data.get("inputs") or {}).items()
        }
        repos = {
            str(k): resolve(v) for k, v in (data.get("repositories") or {}).items()
        }
        state = str(data.get("expect") or "COMPLETED").upper()
        return cls(
            inputs=inputs,
            options=dict(data.get("options") or {}),
            repositories=repos,
            direct_llm=dict(data["direct_llm"]) if data.get("direct_llm") else None,
            expect=state.removeprefix("TASK_STATE_"),
        )


def tar_dir(path: Path) -> bytes:
    """Bản chụp tar.gz của một thư mục (như archiveV2 nền tảng tạo)."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for item in sorted(path.rglob("*")):
            if item.is_file() and ".git" not in item.parts:
                tf.add(item, arcname=item.relative_to(path).as_posix())
    return buf.getvalue()


class FakePlatform:
    """Server HTTP giả: URL ký sẵn `/s3/<khoá>` và webhook `/webhook/<taskToken>`."""

    def __init__(self) -> None:
        """Mở server ở cổng ngẫu nhiên trên 127.0.0.1 (luồng daemon)."""
        self.objects: dict[str, bytes] = {}
        self.callbacks: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        """Lớp handler gắn với platform này."""
        platform = self

        class Handler(BaseHTTPRequestHandler):
            """GET / PUT object, POST webhook."""

            def serve_get(self) -> None:
                """Trả object hoặc 404."""
                data = platform.objects.get(self.path)
                self.send_response(200 if data is not None else 404)
                self.end_headers()
                self.wfile.write(data or b"")

            def serve_put(self) -> None:
                """Ghi object."""
                n = int(self.headers.get("Content-Length", 0))
                with platform.lock:
                    platform.objects[self.path] = self.rfile.read(n)
                self.send_response(200)
                self.end_headers()

            def serve_post(self) -> None:
                """Webhook: ghi lại callback."""
                n = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(n) or b"{}")
                with platform.lock:
                    platform.callbacks.append(body)
                self.send_response(200)
                self.end_headers()

            def log_message(self, *args: Any) -> None:
                """Không in log truy cập."""

        # http.server tìm phương thức theo tên do_<METHOD>
        setattr(Handler, "do_GET", Handler.serve_get)
        setattr(Handler, "do_PUT", Handler.serve_put)
        setattr(Handler, "do_POST", Handler.serve_post)
        return Handler

    @property
    def lock(self) -> threading.Lock:
        """Khoá cho objects / callbacks."""
        return self._lock

    def close(self) -> None:
        """Tắt server."""
        self.server.shutdown()
        self.server.server_close()

    # ---------- E1 / E2 ----------
    def put_object(self, key: str, data: bytes) -> dict[str, Any]:
        """Đặt object, trả ref `{url, sha256, sizeBytes}`."""
        path = f"/s3/{key}"
        with self.lock:
            self.objects[path] = data
        return {
            "url": self.base + path,
            "sha256": hashlib.sha256(data).hexdigest(),
            "sizeBytes": len(data),
        }

    def slot(self, key: str) -> str:
        """URL ký sẵn để agent PUT một khe."""
        return f"{self.base}/s3/{key}"

    def read(self, key: str) -> bytes | None:
        """Object agent đã ghi (None nếu chưa có)."""
        with self.lock:
            return self.objects.get(f"/s3/{key}")

    def read_json(self, key: str) -> Any:
        """Object agent đã ghi, dạng JSON (None nếu chưa có)."""
        data = self.read(key)
        return json.loads(data) if data is not None else None

    # ---------- lệnh ar.run.v1 ----------
    def command(
        self,
        agent: tuple[str, str],
        inputs: dict[str, list[Path]] | None = None,
        **extra: Any,
    ) -> dict[str, Any]:
        """Lệnh ar.run.v1 cho `agent = (agentCode, agentVersion)`.

        inputs: {ô input: [tệp cục bộ]}; extra: trường thêm (options, directLlm,
        repositories, ...). Khe: `result`, `artifact-1`, error.json dưới
        `<commandId>/`.
        """
        command_id = str(int(time.time() * 1000) * 1000 + uuid.uuid4().int % 1000)
        files = []
        for key, paths in (inputs or {}).items():
            entries = []
            for n, path in enumerate(paths, 1):
                ref = self.put_object(f"{command_id}/in/{key}/{n}", path.read_bytes())
                fmt = path.suffix.lstrip(".") or "txt"
                entries.append(
                    {
                        "fileId": f"{key}{n}",
                        "format": fmt,
                        "name": path.name,
                        "ref": ref,
                    }
                )
            files.append({"key": key, "files": entries})
        deadline = (datetime.now(UTC) + timedelta(hours=4)).isoformat()
        return {
            "schema": RUN_SCHEMA,
            "operation": "run",
            "agentCode": agent[0],
            "agentVersion": agent[1],
            "correlation": {
                "jobId": "LOCAL1",
                "commandId": command_id,
                "attempt": 1,
                "mode": "review",
            },
            "limits": {"deadline": deadline.replace("+00:00", "Z")},
            "inputs": files,
            "output": {
                "expiresAt": deadline.replace("+00:00", "Z"),
                "slots": [
                    {
                        "name": name,
                        "url": self.slot(f"{command_id}/{name}"),
                        "maxBytes": 4 << 20,
                    }
                    for name in ("result", "artifact-1")
                ],
            },
            "errorOutput": {
                "url": self.slot(f"{command_id}/error.json"),
                "maxBytes": 65536,
            },
            **extra,
        }

    def build(
        self,
        spec: CommandSpec,
        agent: tuple[str, str],
        key: DirectKey | None = None,
    ) -> dict[str, Any]:
        """Lệnh ar.run.v1 từ lệnh mẫu; directLlm đóng phong bì bằng `key`."""
        cmd = self.command(agent, spec.inputs, options=dict(spec.options))
        if spec.repositories:
            cmd["repositories"] = self.repositories(cmd, spec.repositories)
        if spec.direct_llm:
            if key is None:
                raise ValueError("Lệnh mẫu có direct_llm nhưng không có khoá agent")
            cmd["directLlm"] = self.direct_llm(spec.direct_llm, cmd, key)
        return cmd

    def repositories(
        self, cmd: dict[str, Any], repos: dict[str, Path]
    ) -> list[dict[str, Any]]:
        """`repositories` của lệnh: mỗi thư mục cục bộ một bản chụp archiveV2
        (tar.gz qua URL ký sẵn), như nền tảng giao kho theo cách snapshot."""
        cid = cmd["correlation"]["commandId"]
        return [
            {
                "subsystemCode": code,
                "scmConnectionId": "local",
                "repositoryPath": path.name,
                "commitV2": hashlib.sha1(str(path).encode()).hexdigest(),
                "archiveV2": self.put_object(f"{cid}/repo/{code}", tar_dir(path)),
            }
            for code, path in repos.items()
        ]

    @staticmethod
    def direct_llm(
        conf: dict[str, Any], cmd: dict[str, Any], key: DirectKey
    ) -> dict[str, Any]:
        """directLlm của lệnh: khoá đọc từ biến môi trường, đóng phong bì cho agent."""
        env = str(conf.get("api_key_env") or "")
        secret = os.environ.get(env, "") if env else str(conf.get("api_key") or "")
        if not secret:
            raise ValueError(f"direct_llm cần khoá: đặt biến môi trường {env!r}")
        exp = (datetime.now(UTC) + timedelta(hours=4)).isoformat()
        payload = {
            "apiKey": secret,
            "exp": exp,
            "commandId": cmd["correlation"]["commandId"],
            "agentCode": cmd["agentCode"],
            "agentVersion": cmd["agentVersion"],
        }
        model = str(conf.get("model") or "claude-sonnet-5-5")
        out: dict[str, Any] = {
            "providerType": str(conf.get("provider") or "anthropic_api"),
            "model": model,
            "modelAllowlist": [model],
            "maxOutputTokens": int(conf.get("max_output_tokens") or 8192),
            "dataBoundary": "external_masked",
            "connectionId": "local",
            "credential": key.seal(payload),
        }
        if conf.get("base_url"):
            out["baseUrl"] = str(conf["base_url"])
        return out

    def send_params(
        self, cmd: dict[str, Any], message_id: str | None = None
    ) -> dict[str, Any]:
        """params của SendMessage cho lệnh, webhook trỏ về platform này."""
        token = uuid.uuid4().hex
        return {
            "message": {
                "messageId": message_id or f"{cmd['correlation']['commandId']}-1",
                "role": "ROLE_USER",
                "parts": [{"mediaType": "application/json", "data": cmd}],
            },
            "configuration": {
                "blocking": False,
                "pushNotificationConfig": {
                    "url": f"{self.base}/webhook/{token}",
                    "token": token,
                    "authentication": {"scheme": "Bearer", "credentials": token},
                },
            },
        }

    # ---------- P3 ----------
    def updates(self, task_id: str) -> list[dict[str, Any]]:
        """Các statusUpdate đã nhận của một task, theo thứ tự."""
        with self.lock:
            return [
                c["statusUpdate"]
                for c in self.callbacks
                if c.get("statusUpdate", {}).get("taskId") == task_id
            ]

    def wait_final(self, task_id: str, timeout: float = 60) -> dict[str, Any]:
        """Chờ callback cuối (final) của task; TimeoutError nếu quá hạn."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for update in self.updates(task_id):
                if update.get("final") and update["status"]["state"] in TERMINAL:
                    return update
            time.sleep(0.05)
        raise TimeoutError(f"Task {task_id} chưa kết thúc sau {timeout:g}s")


def message_text(content: Any) -> str:
    """Văn bản của `content` (chuỗi hoặc danh sách khối) trong Messages API."""
    if isinstance(content, str):
        return content
    return "".join(b.get("text", "") for b in content if isinstance(b, dict))


class FakeMessagesApi:
    """Anthropic Messages API giả (B5 `anthropic_api`): POST /v1/messages, 127.0.0.1.

    Lớp con hiện thực `reply(body)`: văn bản trả lời cho thân lời gọi. Thiếu
    `x-api-key` hoặc khoá bắt đầu bằng `sai` -> 401; khoá `sk-cham-<giây>` -> mỗi lời
    gọi mất chừng đó giây (còn lại: `delay`). `requests` giữ khoá, header
    authorization và thân đã nhận; `max_active` là số lời gọi đồng thời cao nhất.
    """

    def __init__(self, port: int = 0, delay: float = 0) -> None:
        """port 0: cổng ngẫu nhiên."""
        self.delay = delay
        self.requests: list[dict[str, Any]] = []
        self.active = 0
        self.max_active = 0
        self.lock = threading.Lock()
        self.server = ThreadingHTTPServer(("127.0.0.1", port), self._handler())
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def reply(self, body: dict[str, Any]) -> str:
        """Văn bản trả lời cho một lời gọi; lớp con hiện thực."""
        raise NotImplementedError(f"{type(self).__name__} phải hiện thực reply")

    def start(self) -> "FakeMessagesApi":
        """Chạy nền."""
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def set_delay(self, seconds: float) -> None:
        """Đổi độ trễ của các lời gọi sau (bộ kiểm hợp đồng cần task đang chạy)."""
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
        with self.lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        try:
            text = self.reply(body)
            slow = re.match(r"sk-cham-([\d.]+)", key)
            time.sleep(float(slow.group(1)) if slow else self.delay)
        finally:
            with self.lock:
                self.active -= 1
        prompt = "".join(message_text(m["content"]) for m in body["messages"])
        return 200, {
            "id": f"msg_{uuid.uuid4().hex[:12]}",
            "type": "message",
            "role": "assistant",
            "model": body["model"],
            "content": [{"type": "text", "text": text}],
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
