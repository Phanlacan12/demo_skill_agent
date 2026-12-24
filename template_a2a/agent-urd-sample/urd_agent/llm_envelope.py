# Vendored from platform-full/gateway/src/arllmgw/envelope.py (single-file, keep
# identical) — phong bì directLlm.credential.
"""credentialEnvelope (alg "RSA-OAEP-256+A256GCM") — seal / open. Self-contained:
depends only on `cryptography` and the standard library, so the platform can vendor
(copy) this single file to produce envelopes.

Layout (all binary, concatenated, then base64url WITHOUT padding → `ciphertext`):

    wrapped_cek  k bytes   RSA-OAEP(SHA-256, MGF1-SHA-256, no label) of a fresh 32-byte
                           AES key (k = modulus bytes, 384 for RSA-3072, 512 for
                           RSA-4096)
    iv           12 bytes  random GCM nonce
    body         n bytes   AES-256-GCM ciphertext of the secret (UTF-8)
    tag          16 bytes  GCM tag

GCM additional authenticated data (AAD) = ASCII "RSA-OAEP-256+A256GCM:" + keyId (binds
the envelope to its keyId).
The JSON object sent to the gateway: {"keyId": <keyId>, "alg": "RSA-OAEP-256+A256GCM",
"ciphertext": <base64url>}.
RSA keys: at least 2048 bits accepted; 3072 bits recommended (keygen default)."""

from __future__ import annotations

import base64
import os

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

ALG = "RSA-OAEP-256+A256GCM"
IV_BYTES = 12
TAG_BYTES = 16
CEK_BYTES = 32
MIN_RSA_BITS = 2048
_OAEP = padding.OAEP(
    mgf=padding.MGF1(algorithm=hashes.SHA256()), algorithm=hashes.SHA256(), label=None
)


class EnvelopeError(Exception):
    """Envelope cannot be opened. The message never contains key material or
    plaintext."""


def b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64url_decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def aad(key_id: str) -> bytes:
    return f"{ALG}:{key_id}".encode()


def load_public_key(pem: bytes) -> rsa.RSAPublicKey:
    key = serialization.load_pem_public_key(pem)
    if not isinstance(key, rsa.RSAPublicKey) or key.key_size < MIN_RSA_BITS:
        raise EnvelopeError(f"public key must be RSA >= {MIN_RSA_BITS} bits")
    return key


def load_private_key(pem: bytes, password: bytes | None = None) -> rsa.RSAPrivateKey:
    key = serialization.load_pem_private_key(pem, password=password)
    if not isinstance(key, rsa.RSAPrivateKey) or key.key_size < MIN_RSA_BITS:
        raise EnvelopeError(f"private key must be RSA >= {MIN_RSA_BITS} bits")
    return key


def seal(secret: bytes, public_key_pem: bytes, key_id: str) -> dict[str, str]:
    """Encrypt `secret` for the gateway key `key_id`; returns the credentialEnvelope
    object."""
    if not key_id or len(key_id) > 64:
        raise ValueError("keyId must be 1-64 characters")
    pub = load_public_key(public_key_pem)
    cek = AESGCM.generate_key(bit_length=256)
    iv = os.urandom(IV_BYTES)
    body = AESGCM(cek).encrypt(iv, secret, aad(key_id))
    wrapped = pub.encrypt(cek, _OAEP)
    return {
        "keyId": key_id,
        "alg": ALG,
        "ciphertext": b64url_encode(wrapped + iv + body),
    }


def open_envelope(
    ciphertext: str, private_key: rsa.RSAPrivateKey, key_id: str, alg: str = ALG
) -> bytearray:
    """Decrypt; returns the secret as a bytearray (the caller can overwrite it)."""
    if alg != ALG:
        raise EnvelopeError("unsupported alg")
    try:
        raw = b64url_decode(ciphertext)
    except (ValueError, TypeError):
        raise EnvelopeError("ciphertext is not base64url") from None
    k = private_key.key_size // 8
    if len(raw) < k + IV_BYTES + TAG_BYTES:
        raise EnvelopeError("ciphertext too short")
    wrapped, iv, body = raw[:k], raw[k : k + IV_BYTES], raw[k + IV_BYTES :]
    try:
        cek = private_key.decrypt(wrapped, _OAEP)
        if len(cek) != CEK_BYTES:
            raise EnvelopeError("bad content key")
        return bytearray(AESGCM(cek).decrypt(iv, body, aad(key_id)))
    except EnvelopeError:
        raise
    except Exception:
        raise EnvelopeError("envelope authentication failed") from None


def generate_keypair(bits: int = 3072) -> tuple[bytes, bytes]:
    """New RSA keypair → (private PKCS#8 PEM, public SubjectPublicKeyInfo PEM)."""
    if bits < MIN_RSA_BITS:
        raise ValueError(f"RSA key must be >= {MIN_RSA_BITS} bits")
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


def public_jwk(public_key_pem: bytes, key_id: str | None = None) -> dict[str, str]:
    """Public key as a JWK (kty RSA, n, e[, kid]) — the shape the contract's EncryptTo
    uses."""
    nums = load_public_key(public_key_pem).public_numbers()

    def b(i: int) -> str:
        return b64url_encode(i.to_bytes((i.bit_length() + 7) // 8, "big"))

    jwk = {"kty": "RSA", "n": b(nums.n), "e": b(nums.e)}
    if key_id:
        jwk["kid"] = key_id
    return jwk
