"""Hiện thực cổng ra ngoài của agent (chép từ agent-urd-sample, bỏ phần LLM gateway / git):
- E1 `GET` / E2 `PUT` URL ký sẵn (`PresignedObjectIO`): đọc theo luồng, kiểm cỡ + sha256; không log URL;
- P3 push notification (`PushNotifier`): ít nhất một lần, thử lại khi 5xx / lỗi mạng; không log token;
- khoá RSA của agent (`DirectKey`): mở phong bì `directLlm.credential`, kiểm commandId / agentCode / agentVersion / exp.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from cryptography.hazmat.primitives import serialization

from skillops.a2a import llm_envelope as env
from skillops.a2a.domain import AgentError, input_invalid, internal, invalid_command


class PresignedObjectIO:
    """GET / PUT tệp bằng URL ký sẵn của nền tảng."""

    def __init__(self, max_bytes: int = 10 << 20, timeout: float = 60):
        self.max_bytes, self.timeout = max_bytes, timeout

    def get(self, ref: dict[str, Any], max_bytes: int | None = None) -> bytes:
        """E1: tải theo luồng, dừng khi vượt trần; kiểm sizeBytes và sha256 với `ref`."""
        limit = max_bytes or self.max_bytes
        buf = io.BytesIO()
        try:
            with httpx.stream("GET", ref["url"], timeout=self.timeout) as r:
                if r.status_code != 200:  # 403 / 404: URL hết hạn hoặc sai → nền tảng giao lần thử mới với URL mới
                    raise input_invalid("INPUT-003", f"input download failed (HTTP {r.status_code})", retryable=True)
                for chunk in r.iter_bytes():
                    buf.write(chunk)
                    if buf.tell() > limit:
                        raise input_invalid("INPUT-002", "input file exceeds the size limit")
        except httpx.HTTPError:
            raise input_invalid("INPUT-003", "input download failed (network error)", retryable=True) from None
        data = buf.getvalue()
        size = ref.get("sizeBytes")
        if size is not None and int(size) != len(data):
            raise input_invalid("INPUT-002", "input file size does not match sizeBytes")
        if hashlib.sha256(data).hexdigest() != ref.get("sha256"):
            raise input_invalid("INPUT-002", "input file sha256 does not match")
        return data

    def put(self, url: str, data: bytes, media: str, max_bytes: int | None = None) -> None:
        """E2: ghi một khe; không vượt maxBytes của khe."""
        if max_bytes and len(data) > max_bytes:
            raise internal("output exceeds the slot maxBytes")
        try:
            r = httpx.put(url, content=data, headers={"Content-Type": media}, timeout=self.timeout)
        except httpx.HTTPError:
            raise internal("output upload failed (network error)", retryable=True) from None
        if r.status_code >= 300:
            raise internal(f"output upload failed (HTTP {r.status_code})", retryable=True)


class PushNotifier:
    """P3: POST statusUpdate tới webhook của task. 2xx / 4xx → dừng; 5xx / lỗi mạng → thử lại (giãn 1-3-5 s)."""

    def __init__(self, config: dict[str, Any], attempts: int = 3, timeout: float = 10, sleep=time.sleep):
        self.url = config.get("url") or ""
        self.token = (config.get("authentication") or {}).get("credentials") or config.get("token") or ""
        self.attempts, self.timeout, self._sleep = attempts, timeout, sleep

    def send(self, body: dict[str, Any]) -> None:
        if not self.url:
            return
        headers = {"Authorization": f"Bearer {self.token}", "Content-Type": "application/a2a+json"}
        payload = json.dumps(body, ensure_ascii=False).encode()
        for n in range(self.attempts):
            try:
                if httpx.post(self.url, content=payload, headers=headers, timeout=self.timeout).status_code < 500:
                    return
            except httpx.HTTPError:
                pass
            if n < self.attempts - 1:
                self._sleep(1 + n * 2)


class DirectKey:
    """Khoá RSA bí mật (≥ 3072 bit) của agent, mở `directLlm.credential` (phong bì RSA-OAEP-256+A256GCM).

    Khoá công khai đi vào card (`llmAccess.direct.credentialEncryption`); keyId = JWK thumbprint (RFC 7638) nếu không
    đặt `AGENT_LLM_KEY_ID`. Bản rõ (khoá AI) không log, không ghi đĩa, không đưa vào prompt / đầu ra.
    """

    def __init__(self, private_pem: bytes, key_id: str = ""):
        self._key = env.load_private_key(private_pem)
        if self._key.key_size < 3072:
            raise ValueError("directLlm key must be RSA >= 3072 bits")
        pub = self._key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        jwk = env.public_jwk(pub)
        thumbprint = json.dumps({"e": jwk["e"], "kty": "RSA", "n": jwk["n"]}, separators=(",", ":")).encode()
        self.key_id = key_id or env.b64url_encode(hashlib.sha256(thumbprint).digest())
        self.public_jwk = {**jwk, "kid": self.key_id}

    @classmethod
    def from_env(cls) -> DirectKey | None:
        path = os.environ.get("AGENT_LLM_PRIVATE_KEY_FILE", "")
        return cls(Path(path).read_bytes(), os.environ.get("AGENT_LLM_KEY_ID", "")) if path else None

    def open(self, credential: dict[str, Any], bind: dict[str, str], now: datetime | None = None) -> dict[str, Any]:
        """Mở phong bì → DirectCredentialPayload.

        Sai keyId / không mở được / không đúng lượt / hết hạn → invalid_command.
        """
        if credential.get("keyId") != self.key_id:
            raise invalid_command("credential envelope is not addressed to this agent key")
        try:
            plain = env.open_envelope(
                str(credential.get("ciphertext") or ""), self._key, self.key_id, str(credential.get("alg") or "")
            )
        except env.EnvelopeError:
            raise invalid_command("credential envelope could not be opened") from None
        try:
            payload = json.loads(bytes(plain))
        except ValueError:
            raise invalid_command("credential envelope plaintext is not JSON") from None
        finally:
            plain[:] = b"\0" * len(plain)
        if not isinstance(payload, dict) or not payload.get("apiKey"):
            raise invalid_command("credential envelope has no apiKey")
        if any(str(payload.get(k) or "") != v for k, v in bind.items()):
            raise invalid_command("credential envelope belongs to another run or agent version")
        try:
            exp = datetime.fromisoformat(str(payload.get("exp")).replace("Z", "+00:00"))
        except ValueError:
            raise invalid_command("credential envelope has no valid exp") from None
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=UTC)
        if exp <= (now or datetime.now(UTC)):
            raise invalid_command("credential envelope has expired")
        return payload


__all__ = ["AgentError", "DirectKey", "PresignedObjectIO", "PushNotifier"]
