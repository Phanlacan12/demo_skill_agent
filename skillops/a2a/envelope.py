"""Phong bì `directLlm.credential` (alg `RSA-OAEP-256+A256GCM`) và khoá của agent.

Cùng định dạng với `platform-full/gateway/src/arllmgw/envelope.py` (bản kèm trong
agent mẫu `urd_agent/llm_envelope.py`), viết lại theo chuẩn code của skillops:

    ciphertext = base64url không đệm của
        wrapped_cek  k byte   RSA-OAEP(SHA-256, MGF1-SHA-256) của khoá AES 32 byte
        iv           12 byte  nonce GCM
        body + tag   n + 16   AES-256-GCM của bí mật
    AAD = "RSA-OAEP-256+A256GCM:" + keyId

`DirectKey` là khoá bí mật của agent: khoá công khai (JWK) đi vào card, `open()` mở
phong bì thành `DirectCredentialPayload` và kiểm keyId, commandId / agentCode /
agentVersion, exp. Bản rõ không log, không lưu.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from skillops.a2a.errors import AgentError, invalid_command

ALG = "RSA-OAEP-256+A256GCM"
IV_BYTES = 12
TAG_BYTES = 16
CEK_BYTES = 32
MIN_RSA_BITS = 2048
AGENT_MIN_RSA_BITS = 3072
KEY_FILE_ENV = "AGENT_LLM_PRIVATE_KEY_FILE"
KEY_ID_ENV = "AGENT_LLM_KEY_ID"


class EnvelopeError(Exception):
    """Không mở được phong bì; thông điệp không bao giờ chứa khoá hay bản rõ."""


def oaep() -> padding.OAEP:
    """RSA-OAEP với SHA-256, MGF1-SHA-256, không label."""
    return padding.OAEP(
        mgf=padding.MGF1(algorithm=hashes.SHA256()),
        algorithm=hashes.SHA256(),
        label=None,
    )


def b64url_encode(data: bytes) -> str:
    """base64url không đệm."""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64url_decode(text: str) -> bytes:
    """Ngược của b64url_encode."""
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def aad(key_id: str) -> bytes:
    """AAD gắn phong bì với keyId."""
    return f"{ALG}:{key_id}".encode()


def load_public_key(pem: bytes) -> rsa.RSAPublicKey:
    """Khoá công khai RSA ≥ MIN_RSA_BITS từ PEM."""
    key = serialization.load_pem_public_key(pem)
    if not isinstance(key, rsa.RSAPublicKey) or key.key_size < MIN_RSA_BITS:
        raise EnvelopeError(f"khoá công khai phải là RSA ≥ {MIN_RSA_BITS} bit")
    return key


def load_private_key(pem: bytes) -> rsa.RSAPrivateKey:
    """Khoá bí mật RSA ≥ MIN_RSA_BITS từ PEM (không mật khẩu)."""
    key = serialization.load_pem_private_key(pem, password=None)
    if not isinstance(key, rsa.RSAPrivateKey) or key.key_size < MIN_RSA_BITS:
        raise EnvelopeError(f"khoá bí mật phải là RSA ≥ {MIN_RSA_BITS} bit")
    return key


def seal(secret: bytes, public_key_pem: bytes, key_id: str) -> dict[str, str]:
    """Mã hoá `secret` cho khoá `key_id` (phía nền tảng; skillops dùng khi test /
    eval / smoke)."""
    if not key_id or len(key_id) > 64:
        raise ValueError("keyId phải dài 1–64 ký tự")
    pub = load_public_key(public_key_pem)
    cek = AESGCM.generate_key(bit_length=256)
    iv = os.urandom(IV_BYTES)
    body = AESGCM(cek).encrypt(iv, secret, aad(key_id))
    wrapped = pub.encrypt(cek, oaep())
    return {
        "keyId": key_id,
        "alg": ALG,
        "ciphertext": b64url_encode(wrapped + iv + body),
    }


def open_envelope(
    ciphertext: str, private_key: rsa.RSAPrivateKey, key_id: str, alg: str = ALG
) -> bytearray:
    """Giải mã; trả bytearray để bên gọi xoá trắng sau khi dùng."""
    if alg != ALG:
        raise EnvelopeError("alg không hỗ trợ")
    try:
        raw = b64url_decode(ciphertext)
    except (ValueError, TypeError):
        raise EnvelopeError("ciphertext không phải base64url") from None
    k = private_key.key_size // 8
    if len(raw) < k + IV_BYTES + TAG_BYTES:
        raise EnvelopeError("ciphertext quá ngắn")
    wrapped, iv, body = raw[:k], raw[k : k + IV_BYTES], raw[k + IV_BYTES :]
    try:
        cek = private_key.decrypt(wrapped, oaep())
    except ValueError:
        raise EnvelopeError("không mở được khoá nội dung") from None
    if len(cek) != CEK_BYTES:
        raise EnvelopeError("khoá nội dung sai cỡ")
    try:
        return bytearray(AESGCM(cek).decrypt(iv, body, aad(key_id)))
    except InvalidTag:
        raise EnvelopeError("phong bì không xác thực được") from None


def generate_keypair(bits: int = AGENT_MIN_RSA_BITS) -> tuple[bytes, bytes]:
    """Cặp khoá RSA mới -> (PEM PKCS#8 bí mật, PEM SubjectPublicKeyInfo công khai)."""
    if bits < MIN_RSA_BITS:
        raise ValueError(f"khoá RSA phải ≥ {MIN_RSA_BITS} bit")
    key = rsa.generate_private_key(public_exponent=65537, key_size=bits)
    priv = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    pub = key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return priv, pub


def public_jwk(public_key_pem: bytes) -> dict[str, str]:
    """Khoá công khai dạng JWK `{kty, n, e}`."""
    nums = load_public_key(public_key_pem).public_numbers()

    def b(i: int) -> str:
        """Số nguyên -> base64url big-endian."""
        return b64url_encode(i.to_bytes((i.bit_length() + 7) // 8, "big"))

    return {"kty": "RSA", "n": b(nums.n), "e": b(nums.e)}


def jwk_thumbprint(jwk: dict[str, str]) -> str:
    """JWK thumbprint RFC 7638 (SHA-256) của khoá RSA."""
    canonical = json.dumps(
        {"e": jwk["e"], "kty": "RSA", "n": jwk["n"]}, separators=(",", ":")
    )
    return b64url_encode(hashlib.sha256(canonical.encode()).digest())


def bad_envelope(detail: str) -> AgentError:
    """Phong bì sai: invalid_command (TASK-400), không lộ chi tiết khoá."""
    return invalid_command(detail)


class DirectKey:
    """Khoá RSA bí mật của agent để mở `directLlm.credential`."""

    def __init__(self, private_pem: bytes, key_id: str = "") -> None:
        """key_id bỏ trống: JWK thumbprint của khoá công khai."""
        self._key = load_private_key(private_pem)
        if self._key.key_size < AGENT_MIN_RSA_BITS:
            raise ValueError(f"khoá directLlm phải là RSA ≥ {AGENT_MIN_RSA_BITS} bit")
        pub = self._key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        self.public_pem = pub
        jwk = public_jwk(pub)
        self.key_id = key_id or jwk_thumbprint(jwk)
        self.public_jwk: dict[str, str] = {**jwk, "kid": self.key_id}

    @classmethod
    def from_file(cls, path: str | Path, key_id: str = "") -> DirectKey:
        """Khoá từ tệp PEM (secret mount)."""
        return cls(Path(path).read_bytes(), key_id)

    @classmethod
    def from_env(cls) -> DirectKey | None:
        """Khoá từ AGENT_LLM_PRIVATE_KEY_FILE (+ AGENT_LLM_KEY_ID); None nếu thiếu."""
        path = os.environ.get(KEY_FILE_ENV, "")
        return cls.from_file(path, os.environ.get(KEY_ID_ENV, "")) if path else None

    def seal(self, payload: dict[str, Any]) -> dict[str, str]:
        """Đóng phong bì cho chính khoá này (test / eval / smoke đóng vai nền tảng)."""
        body = json.dumps(payload, ensure_ascii=False).encode()
        return seal(body, self.public_pem, self.key_id)

    def open(
        self,
        credential: dict[str, Any],
        bind: dict[str, str],
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """Mở phong bì -> DirectCredentialPayload; sai bất kỳ điều kiện nào -> lỗi.

        Kiểm: keyId là của khoá này; bản rõ là JSON có apiKey; commandId /
        agentCode / agentVersion khớp `bind`; exp chưa qua.
        """
        if credential.get("keyId") != self.key_id:
            raise bad_envelope("Phong bì khoá AI không dành cho khoá của agent này")
        try:
            plain = open_envelope(
                str(credential.get("ciphertext") or ""),
                self._key,
                self.key_id,
                str(credential.get("alg") or ""),
            )
        except EnvelopeError:
            raise bad_envelope("Không mở được phong bì khoá AI") from None
        try:
            payload = json.loads(bytes(plain))
        except ValueError:
            raise bad_envelope("Bản rõ phong bì khoá AI không phải JSON") from None
        finally:
            plain[:] = b"\0" * len(plain)
        if not isinstance(payload, dict) or not payload.get("apiKey"):
            raise bad_envelope("Phong bì khoá AI thiếu apiKey")
        if any(str(payload.get(k) or "") != v for k, v in bind.items()):
            raise bad_envelope("Phong bì khoá AI không thuộc lượt chạy / agent này")
        try:
            exp = datetime.fromisoformat(str(payload.get("exp")).replace("Z", "+00:00"))
        except ValueError:
            raise bad_envelope("Phong bì khoá AI thiếu hạn") from None
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=UTC)
        if exp <= (now or datetime.now(UTC)):
            raise bad_envelope("Phong bì khoá AI đã hết hạn")
        return payload
