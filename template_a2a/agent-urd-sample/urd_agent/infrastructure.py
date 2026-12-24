"""Hiện thực các cổng: tệp qua URL ký sẵn (S3), lấy kho git, push notification A2A, LLM
(gateway hoặc trực tiếp)."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, ClassVar

import httpx
from cryptography.hazmat.primitives import serialization
from urd_agent import llm_envelope as env
from urd_agent.domain import AgentError, LlmError, Usage, internal, need_ai_key


class PresignedObjectIO:
    """GET / PUT tệp bằng URL ký sẵn của nền tảng; kiểm cỡ và sha256 khi tải."""

    def __init__(self, max_bytes: int = 50 << 20, timeout: float = 60):
        self.max_bytes, self.timeout = max_bytes, timeout

    def get(self, ref: dict[str, Any]) -> bytes:
        buf = io.BytesIO()
        with httpx.stream("GET", ref["url"], timeout=self.timeout) as r:
            if r.status_code != 200:
                raise AgentError(
                    "input_invalid",
                    "INPUT-003",
                    "read",
                    f"Không tải được tệp (HTTP {r.status_code})",
                    retryable=True,
                )
            for chunk in r.iter_bytes():
                buf.write(chunk)
                if buf.tell() > self.max_bytes:
                    raise AgentError(
                        "input_invalid", "INPUT-002", "read", "Tệp vượt cỡ cho phép"
                    )
        data = buf.getvalue()
        if hashlib.sha256(data).hexdigest() != ref.get("sha256"):
            raise AgentError(
                "input_invalid", "INPUT-002", "read", "sha256 của tệp không khớp"
            )
        return data

    def put(self, url: str, data: bytes, media: str) -> None:
        r = httpx.put(
            url, content=data, headers={"Content-Type": media}, timeout=self.timeout
        )
        if r.status_code >= 300:
            raise internal(
                f"Không ghi được đầu ra (HTTP {r.status_code})", retryable=True
            )


class GitRepoFetcher:
    """Lấy kho đúng commit: bản chụp archiveV2 (tar.gz) hoặc clone bằng PAT (cloneUrl +
    credential). Không log PAT."""

    def __init__(self, objects: PresignedObjectIO):
        self.objects = objects

    def fetch(self, repo: dict[str, Any], dest: Path) -> str:
        target = dest / re.sub(
            r"[^A-Za-z0-9_.-]", "_", repo.get("subsystemCode") or "repo"
        )
        target.mkdir(parents=True, exist_ok=True)
        if repo.get("archiveV2"):
            how = self._extract(repo, target)
        elif repo.get("cloneUrl"):
            how = self._clone(repo, target)
        else:
            raise AgentError(
                "input_invalid",
                "INPUT-001",
                "read",
                "Kho mã không có bản chụp hay địa chỉ clone",
            )
        files = sum(
            1 for p in target.rglob("*") if p.is_file() and ".git" not in p.parts
        )
        return (
            f"{repo.get('subsystemCode', '')} {_label(repo)}: "
            f"{how} thành công, {files} tệp"
        )

    def _extract(self, repo: dict[str, Any], target: Path) -> str:
        try:
            with tarfile.open(
                fileobj=io.BytesIO(self.objects.get(repo["archiveV2"])), mode="r:gz"
            ) as tf:
                tf.extractall(target, filter="data")
        except tarfile.TarError:
            raise AgentError(
                "input_invalid",
                "INPUT-003",
                "read",
                f"Bản chụp kho {_label(repo)} hỏng",
            ) from None
        return "bản chụp"

    @staticmethod
    def _clone(repo: dict[str, Any], target: Path) -> str:
        cred = repo.get("credential") or {}
        basic = base64.b64encode(
            f"{cred.get('username') or 'oauth2'}:{cred.get('secret', '')}".encode()
        ).decode()
        git = ["git", "-C", str(target)]
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
        try:
            subprocess.run(
                ["git", "init", "-q", str(target)],
                check=True,
                capture_output=True,
                timeout=30,
            )
            subprocess.run(
                [
                    *git,
                    "-c",
                    f"http.extraHeader=Authorization: Basic {basic}",
                    "fetch",
                    "-q",
                    "--depth",
                    "1",
                    repo["cloneUrl"],
                    repo.get("commitV2", ""),
                ],
                check=True,
                capture_output=True,
                timeout=600,
                env=env,
            )
            subprocess.run(
                [*git, "checkout", "-q", "FETCH_HEAD"],
                check=True,
                capture_output=True,
                timeout=120,
            )
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            raise AgentError(
                "input_invalid",
                "INPUT-003",
                "read",
                f"Không lấy được kho {_label(repo)}",
                retryable=True,
            ) from None
        return "clone bằng PAT"


def _label(repo: dict[str, Any]) -> str:
    return f"{repo.get('repositoryPath', '')} @{repo.get('commitV2', '')[:7]}"


class PushNotifier:
    """Push notification A2A (dự thảo 5.2): gửi ít nhất một lần, thử lại 3 lần; mất thì
    nền tảng đối soát bằng GetTask."""

    def __init__(self, config: dict[str, Any], attempts: int = 3, timeout: float = 10):
        self.url = config.get("url") or ""
        self.token = (
            (config.get("authentication") or {}).get("credentials")
            or config.get("token")
            or ""
        )
        self.attempts, self.timeout = attempts, timeout

    def send(self, body: dict[str, Any]) -> None:
        if not self.url:
            return
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/a2a+json",
        }
        for n in range(self.attempts):
            try:
                if (
                    httpx.post(
                        self.url, json=body, headers=headers, timeout=self.timeout
                    ).status_code
                    < 500
                ):
                    return
            except httpx.HTTPError:
                pass
            time.sleep(1 + n * 2)


# ── LLM: qua gateway của nền tảng (execution) hoặc gọi thẳng nhà cung cấp
# (directLlm) ──────────────────────────────────────────────────────────────────────────
TOO_LONG = re.compile(
    r"too long|context (length|window|limit)|maximum context|too many tokens"
    r"|prompt is too",
    re.IGNORECASE,
)
ANTHROPIC_URL = "https://api.anthropic.com"


def _bad(detail: str) -> AgentError:
    return AgentError("invalid_command", "TASK-400", "score", detail)


class DirectKey:
    """Khoá RSA bí mật của agent để mở directLlm.credential (phong bì
    RSA-OAEP-256+A256GCM). Khoá công khai đi vào card
    (llmAccess.direct.credentialEncryption); keyId = JWK thumbprint (RFC 7638) nếu
    không đặt. Bản rõ không log, không lưu.
    """

    def __init__(self, private_pem: bytes, key_id: str = ""):
        self._key = env.load_private_key(private_pem)
        if self._key.key_size < 3072:
            raise ValueError("khoá directLlm phải là RSA ≥ 3072 bit")
        pub = self._key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        jwk = env.public_jwk(pub)
        self.key_id = key_id or env.b64url_encode(
            hashlib.sha256(
                json.dumps(
                    {"e": jwk["e"], "kty": "RSA", "n": jwk["n"]}, separators=(",", ":")
                ).encode()
            ).digest()
        )
        self.public_jwk = {**jwk, "kid": self.key_id}

    @classmethod
    def from_env(cls) -> DirectKey | None:
        path = os.environ.get("AGENT_LLM_PRIVATE_KEY_FILE", "")
        return (
            cls(Path(path).read_bytes(), os.environ.get("AGENT_LLM_KEY_ID", ""))
            if path
            else None
        )

    def open(
        self,
        credential: dict[str, Any],
        bind: dict[str, str],
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """Mở phong bì → DirectCredentialPayload; kiểm keyId, commandId / agentCode /
        agentVersion và exp."""
        if credential.get("keyId") != self.key_id:
            raise _bad("Phong bì khoá AI không dành cho khoá của agent này")
        try:
            plain = env.open_envelope(
                str(credential.get("ciphertext") or ""),
                self._key,
                self.key_id,
                str(credential.get("alg") or ""),
            )
        except env.EnvelopeError:
            raise _bad("Không mở được phong bì khoá AI") from None
        try:
            payload = json.loads(bytes(plain))
        except ValueError:
            raise _bad("Bản rõ phong bì khoá AI không phải JSON") from None
        finally:
            plain[:] = b"\0" * len(plain)
        if not isinstance(payload, dict) or not payload.get("apiKey"):
            raise _bad("Phong bì khoá AI thiếu apiKey")
        if any(str(payload.get(k) or "") != v for k, v in bind.items()):
            raise _bad("Phong bì khoá AI không thuộc lượt chạy / phiên bản agent này")
        try:
            exp = datetime.fromisoformat(str(payload.get("exp")))
        except ValueError:
            raise _bad("Phong bì khoá AI thiếu hạn") from None
        if exp <= (now or datetime.now(UTC)):
            raise _bad("Phong bì khoá AI đã hết hạn")
        return payload


CLAUDE_CLI_ARGS = [
    "-p",
    "--output-format",
    "json",
    "--tools",
    "",
    "--strict-mcp-config",
    "--no-session-persistence",
]
CLI_ENV = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "CLAUDE_CONFIG_DIR")
CLI_AUTH = re.compile(
    r"401|invalid api key|authentication|oauth token|not logged in|please run /login",
    re.IGNORECASE,
)


def claude_cli() -> str:
    """Đường dẫn Claude Code CLI (AGENT_CLAUDE_CLI, mặc định `claude` trên PATH); "" khi
    không có."""
    return shutil.which(os.environ.get("AGENT_CLAUDE_CLI", "claude")) or ""


def cli_login() -> bool:
    """Agent có đăng nhập Claude CLI của chính nó (token gói thuê bao hoặc khoá API
    trong môi trường)."""
    return bool(
        os.environ.get("CLAUDE_CODE_OAUTH_TOKEN") or os.environ.get("ANTHROPIC_API_KEY")
    )


class CliLlm:
    """directLlm providerType claude_cli: chạy Claude Code CLI một lần mỗi lời gọi, như
    gateway (không công cụ, không MCP, không lưu phiên, thư mục tạm rỗng, chỉ biến môi
    trường cần thiết). Prompt qua stdin; JSON Schema qua --json-schema.
    Đăng nhập: token trong phong bì (sk-ant-oat… → CLAUDE_CODE_OAUTH_TOKEN, khác →
    ANTHROPIC_API_KEY); không có → đăng nhập của agent. Usage = trường usage CLI trả về;
    requestId = session_id của lần chạy.
    """

    def __init__(self, exe: str, model: str, token: str, provider: str, timeout: float):
        self.exe, self.model, self.provider, self.timeout = (
            exe,
            model,
            provider,
            timeout,
        )
        self.via = "direct"
        self._token = token

    def _env(self) -> dict[str, str]:
        env = {k: os.environ[k] for k in CLI_ENV if os.environ.get(k)}
        if self._token:
            env[
                (
                    "CLAUDE_CODE_OAUTH_TOKEN"
                    if self._token.startswith("sk-ant-oat")
                    else "ANTHROPIC_API_KEY"
                )
            ] = self._token
        else:
            env.update(
                {
                    k: os.environ[k]
                    for k in ("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY")
                    if os.environ.get(k)
                }
            )
        return env

    def ask(
        self, system: str, user: str, schema: dict[str, Any], max_tokens: int = 0
    ) -> tuple[Any, Usage]:
        argv = [
            self.exe,
            *CLAUDE_CLI_ARGS,
            "--json-schema",
            json.dumps(schema, ensure_ascii=False),
            "--system-prompt",
            system,
            "--model",
            self.model,
        ]
        t0 = time.monotonic()

        def failed(kind: str, code: str, detail: str = "") -> LlmError:
            return LlmError(
                kind,
                code,
                detail,
                used=Usage(
                    failed=1,
                    model=self.model,
                    via=self.via,
                    provider=self.provider,
                    duration_ms=int((time.monotonic() - t0) * 1000),
                ),
            )

        with tempfile.TemporaryDirectory(prefix="urd-cli-") as cwd:
            try:
                r = subprocess.run(
                    argv,
                    input=user.encode(),
                    capture_output=True,
                    cwd=cwd,
                    env=self._env(),
                    timeout=self.timeout,
                    check=False,
                )
            except subprocess.TimeoutExpired:
                raise failed(
                    "unavailable", "CLI-504", f"Claude CLI quá {int(self.timeout)} s"
                ) from None
            except OSError as e:
                raise failed("unavailable", "CLI-502", type(e).__name__) from None
        ms = int((time.monotonic() - t0) * 1000)
        try:  # stderr có thể chứa prompt: không đọc, không log
            res = json.loads(r.stdout.decode("utf-8", errors="replace"))
        except ValueError:
            res = None
        if not isinstance(res, dict):
            raise failed(
                "unavailable",
                f"CLI-EXIT-{r.returncode}",
                "Claude CLI không trả đối tượng kết quả",
            )
        if res.get("is_error") or r.returncode != 0:
            text = str(res.get("result") or "")
            raise failed(
                "auth" if CLI_AUTH.search(text) else "unavailable",
                f"CLI-EXIT-{r.returncode}",
            )
        u = res.get("usage") or {}

        def n(k: str) -> int:
            return int(u.get(k) or 0)

        models = list((res.get("modelUsage") or {}).keys())
        used = Usage(
            n("input_tokens"),
            n("output_tokens"),
            1,
            n("cache_read_input_tokens"),
            n("cache_creation_input_tokens"),
            model=models[0] if len(models) == 1 else self.model,
            via=self.via,
            provider=self.provider,
            duration_ms=ms,
            request_ids=[str(res.get("session_id") or f"cli-{uuid.uuid4().hex}")[:200]],
        )
        out = res.get("structured_output")
        if out is None:
            try:
                out = json.loads(
                    str(res.get("result") or "")
                    .strip()
                    .strip("`")
                    .removeprefix("json")
                    .strip()
                )
            except ValueError:
                raise LlmError(
                    "bad_answer",
                    "CLI-JSON",
                    "câu trả lời của Claude CLI không phải JSON",
                    used=used,
                ) from None
        return out, used


class GatewayLlmFactory:
    """Lệnh → phiên LLM.
    - execution: chỉ chấp nhận gateway của nền tảng (LLM_GATEWAY_URL); run token
      không bao giờ đi tới địa chỉ khác.
      Không đặt LLM_GATEWAY_URL (dev) → tin gatewayUrl của lệnh.
    - directLlm: cần DirectKey (card khai llmAccess.modes có direct); mở phong bì,
      gọi thẳng nhà cung cấp.
    Có cả hai → từ chối (hợp đồng: loại trừ nhau)."""

    def __init__(
        self,
        allowed_url: str = "",
        max_tokens: int = 8192,
        timeout: float = 300,
        retries: int = 2,
        direct_key: DirectKey | None = None,
        direct_providers: tuple[str, ...] = ("anthropic_api",),
        self_credential: tuple[str, ...] = (),
        modes: tuple[str, ...] = ("gateway", "direct"),
    ):
        self.allowed, self.max_tokens, self.timeout, self.retries = (
            allowed_url.rstrip("/"),
            max_tokens,
            timeout,
            retries,
        )
        self.direct_key, self.direct_providers, self.self_credential = (
            direct_key,
            direct_providers,
            self_credential,
        )
        self.modes = (
            modes  # llmAccess.modes của card: lệnh phải khớp cách agent đã khai
        )

    def for_task(
        self,
        execution: dict[str, Any],
        direct: dict[str, Any] | None = None,
        bind: dict[str, str] | None = None,
    ) -> MessagesLlm | GatewayLlm | CliLlm | None:
        if direct and execution:
            raise _bad("Lệnh có cả execution và directLlm")
        if direct:
            if "direct" not in self.modes:
                raise _bad("Agent không khai chế độ gọi LLM trực tiếp (directLlm)")
            return self._direct(direct, bind or {})
        if "gateway" not in self.modes:
            if execution:
                raise _bad(
                    "Agent không dùng LLM gateway: lệnh không được mang execution"
                )
            if (
                "direct" in self.modes and "none" not in self.modes
            ):  # card chỉ khai direct: bắt buộc có kết nối AI
                raise need_ai_key(
                    "Lệnh không có directLlm: nền tảng chưa giao khoá API / "
                    "loại LLM của kết nối AI"
                )
            return None
        url, token = str(execution.get("gatewayUrl") or "").rstrip("/"), str(
            execution.get("runToken") or ""
        )
        model = str((execution.get("models") or {}).get("default") or "")
        if not (url and token and model):
            return None
        if (
            execution.get("wire", GATEWAY_WIRE) != GATEWAY_WIRE
        ):  # hợp đồng llm-gateway/v1 (từ A2A 1.7.0)
            raise _bad("wire LLM không hỗ trợ")
        if self.allowed and url != self.allowed:
            raise _bad("gatewayUrl không phải gateway của nền tảng")
        return GatewayLlm(
            url,
            {"Authorization": f"Bearer {token}"},
            model,
            "gateway",
            str(execution.get("providerType") or ""),
            self.max_tokens,
            self.timeout,
            self.retries,
        )

    def _direct(
        self, direct: dict[str, Any], bind: dict[str, str]
    ) -> MessagesLlm | CliLlm:
        if self.direct_key is None:
            raise _bad(
                "Agent không bật chế độ gọi LLM trực tiếp "
                "(thiếu AGENT_LLM_PRIVATE_KEY_FILE)"
            )
        provider = str(direct.get("providerType") or "")
        if provider not in self.direct_providers:
            raise need_ai_key(
                f"Loại kết nối AI {provider or '?'} agent không gọi trực tiếp được"
            )
        if direct.get("credential"):
            token = str(self.direct_key.open(direct["credential"], bind)["apiKey"])
        elif provider in self.self_credential:
            token = ""  # 1.4.0: kết nối không lưu khoá → đăng nhập của agent
        else:
            raise need_ai_key("directLlm không có khoá API (kết nối AI không lưu khoá)")
        model = str(direct.get("model") or "")
        allow = [str(m) for m in direct.get("modelAllowlist") or []]
        if allow and model not in allow:  # như gateway: chỉ model của kết nối AI
            raise _bad(f"model {model or '?'} không thuộc kết nối AI")
        cap = int(direct.get("maxOutputTokens") or 0)
        max_tokens = min(self.max_tokens, cap) if cap else self.max_tokens
        if provider == "claude_cli":
            exe = claude_cli()
            if not exe:
                raise _bad("Agent không có Claude CLI")
            return CliLlm(exe, model, token, provider, max(self.timeout, 900))
        if not token:
            raise need_ai_key("directLlm không có khoá API")
        base = str(direct.get("baseUrl") or ANTHROPIC_URL).rstrip("/")
        return MessagesLlm(
            base,
            {"x-api-key": token},
            model,
            "direct",
            provider,
            max_tokens,
            self.timeout,
            self.retries,
        )


class MessagesLlm:
    """directLlm anthropic_api: POST <base>/v1/messages (Anthropic Messages API của nhà
    cung cấp), structured output theo JSON schema; không stream / tools. x-api-key =
    khoá AI đã mở từ phong bì. Mỗi lần gọi trả Usage = đúng trường usage API trả về
    (input / output / cache đọc / cache ghi) và model thật trong câu trả lời.
    """

    KINDS: ClassVar[dict[str, dict[int, str]]] = {"direct": {401: "auth", 403: "auth"}}

    def __init__(
        self,
        url: str,
        auth: dict[str, str],
        model: str,
        via: str,
        provider: str,
        max_tokens: int,
        timeout: float,
        retries: int,
    ):
        self.url, self.model, self.via, self.provider = url, model, via, provider
        self.max_tokens, self.timeout, self.retries = max_tokens, timeout, retries
        self._headers = {
            **auth,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }

    def ask(
        self, system: str, user: str, schema: dict[str, Any], max_tokens: int = 0
    ) -> tuple[Any, Usage]:
        """Một lời gọi structured output → (JSON đã parse, usage). Từ chối / bị cắt /
        không phải JSON → LlmError bad_answer, token đã tốn vẫn nằm trong `used`."""
        body = {
            "model": self.model,
            "max_tokens": max_tokens or self.max_tokens,
            "system": [
                {"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}
            ],
            "messages": [{"role": "user", "content": user}],
            "output_config": {"format": {"type": "json_schema", "schema": schema}},
        }
        r, fails, ms = self._post(body)
        data = r.json()
        used = self._usage(data, fails, ms)
        if data.get("stop_reason") in ("refusal", "max_tokens"):
            raise LlmError("bad_answer", f"AI dừng: {data['stop_reason']}", used=used)
        text = next(
            (
                b.get("text", "")
                for b in data.get("content") or []
                if b.get("type") == "text"
            ),
            "",
        )
        try:
            return json.loads(text), used
        except ValueError:
            raise LlmError(
                "bad_answer", "câu trả lời của AI không phải JSON", used=used
            ) from None

    def _usage(self, data: dict[str, Any], fails: int = 0, ms: int = 0) -> Usage:
        u = data.get("usage") or {}

        def n(k: str) -> int:
            return int(u.get(k) or 0)

        rid = str(data.get("id") or "")[:200]
        return Usage(
            n("input_tokens"),
            n("output_tokens"),
            1,
            n("cache_read_input_tokens"),
            n("cache_creation_input_tokens"),
            fails,
            model=str(data.get("model") or self.model),
            via=self.via,
            provider=self.provider,
            duration_ms=ms,
            request_ids=[rid] if rid else [],
        )

    def _post(self, body: dict[str, Any]) -> tuple[httpx.Response, int, int]:
        """→ (câu trả lời 200, số lần gọi lỗi trước đó, tổng ms chờ API). Lỗi cuối →
        LlmError mang used = các lần lỗi (failedCalls, durationMs; không có token vì API
        không trả usage)."""
        kinds, fails, ms = self.KINDS[self.via], 0, 0

        def err(kind: str, code: str, detail: str = "") -> LlmError:
            return LlmError(
                kind,
                code,
                detail,
                used=Usage(
                    failed=fails + 1,
                    model=self.model,
                    via=self.via,
                    provider=self.provider,
                    duration_ms=ms,
                ),
            )

        for n in range(self.retries + 1):
            t0 = time.monotonic()
            try:
                r = httpx.post(
                    f"{self.url}/v1/messages",
                    json=body,
                    headers=self._headers,
                    timeout=self.timeout,
                )
            except httpx.HTTPError as e:
                ms += int((time.monotonic() - t0) * 1000)
                if n == self.retries:
                    raise err("unavailable", "LLMGW-502", type(e).__name__) from None
                fails += 1
                time.sleep(2**n)
                continue
            ms += int((time.monotonic() - t0) * 1000)
            code = r.headers.get("x-llmgw-code") or f"HTTP-{r.status_code}"
            if r.status_code == 200:
                return r, fails, ms
            if r.status_code in kinds:
                raise err(kinds[r.status_code], code)
            if r.status_code == 413 or (
                r.status_code == 400 and TOO_LONG.search(r.text)
            ):
                raise err("too_large", code, "vượt ngữ cảnh của model / giới hạn thân")
            if r.status_code in (429, 500, 502, 503, 504, 529) and n < self.retries:
                fails += 1
                time.sleep(min(float(r.headers.get("retry-after") or 2**n), 30))
                continue
            raise err("unavailable", code)
        raise err("unavailable", "LLMGW-502")


GATEWAY_WIRE = "vnpt_llm_v1"


class GatewayLlm(MessagesLlm):
    """LLM gateway của nền tảng theo hợp đồng llm-gateway/v1: POST
    <gatewayUrl>/api/v1/messages, Authorization: Bearer <runToken>, thân camelCase
    (maxTokens, system, messages[].content[] khối text, outputSchema), trả
    ApiResponse<T> chuẩn VNPT (statusCode, messageCode, message, status, transactionId,
    data). Chỉ dạng REST (stream: false).
    Lỗi phân loại theo messageCode: LLMGW-001 mất phiên · LLMGW-402 hết trần chi phí ·
    LLMGW-431 DLP chặn · LLMGW-461 gói thuê bao hết hạn mức · LLMGW-471 nhà cung cấp từ
    chối khoá (không thử lại) · LLMGW-400 / 413 quá cỡ · 429 / 5xx / LLMGW-529 thử lại
    theo Retry-After.
    """

    CODES: ClassVar[dict[str, str]] = {
        "LLMGW-001": "lost_session",
        "LLMGW-402": "cost_cap",
        "LLMGW-431": "dlp",
        "LLMGW-461": "quota",
        "LLMGW-400": "too_large",
        "LLMGW-413": "too_large",
        "LLMGW-471": "auth",
    }
    RETRY: ClassVar[frozenset[int]] = frozenset({429, 500, 502, 503, 504, 529})

    def __init__(self, *a: Any, **k: Any):
        super().__init__(*a, **k)
        self._headers = {
            "Authorization": self._headers["Authorization"],
            "content-type": "application/json",
        }

    def ask(
        self, system: str, user: str, schema: dict[str, Any], max_tokens: int = 0
    ) -> tuple[Any, Usage]:
        body = {
            "model": self.model,
            "maxTokens": max_tokens or self.max_tokens,
            "system": system,
            "messages": [{"role": "user", "content": [{"type": "text", "text": user}]}],
            "outputSchema": schema,
            "stream": False,
        }
        r, fails, ms = self._post(body)
        data = (r.json() or {}).get("data") or {}
        used = self._usage(data, fails, ms)
        if data.get("stopReason") in ("refusal", "max_tokens"):
            raise LlmError("bad_answer", f"AI dừng: {data['stopReason']}", used=used)
        text = next(
            (
                b.get("text", "")
                for b in data.get("content") or []
                if b.get("type") == "text"
            ),
            "",
        )
        try:
            return json.loads(text), used
        except ValueError:
            raise LlmError(
                "bad_answer", "câu trả lời của AI không phải JSON", used=used
            ) from None

    def _usage(self, data: dict[str, Any], fails: int = 0, ms: int = 0) -> Usage:
        u = data.get("usage") or {}

        def n(k: str) -> int:
            return int(u.get(k) or 0)

        rid = str(data.get("id") or "")[:200]
        return Usage(
            n("inputTokens"),
            n("outputTokens"),
            1,
            n("cacheReadTokens"),
            n("cacheCreationTokens"),
            fails,
            model=str(data.get("model") or self.model),
            via=self.via,
            provider=self.provider,
            duration_ms=ms,
            request_ids=[rid] if rid else [],
        )

    def _post(self, body: dict[str, Any]) -> tuple[httpx.Response, int, int]:
        fails, ms = 0, 0

        def err(kind: str, code: str, detail: str = "") -> LlmError:
            return LlmError(
                kind,
                code,
                detail,
                used=Usage(
                    failed=fails + 1,
                    model=self.model,
                    via=self.via,
                    provider=self.provider,
                    duration_ms=ms,
                ),
            )

        for n in range(self.retries + 1):
            t0 = time.monotonic()
            try:
                r = httpx.post(
                    f"{self.url}/api/v1/messages",
                    json=body,
                    headers=self._headers,
                    timeout=self.timeout,
                )
            except httpx.HTTPError as e:
                ms += int((time.monotonic() - t0) * 1000)
                if n == self.retries:
                    raise err("unavailable", "LLMGW-502", type(e).__name__) from None
                fails += 1
                time.sleep(2**n)
                continue
            ms += int((time.monotonic() - t0) * 1000)
            try:
                env = r.json()
            except ValueError:
                env = {}
            code = str(env.get("messageCode") or f"HTTP-{r.status_code}")
            if r.status_code == 200 and code == "API-00000":
                return r, fails, ms
            if code in self.CODES:
                raise err(self.CODES[code], code, str(env.get("message") or "")[:200])
            if r.status_code in self.RETRY and n < self.retries:
                fails += 1
                time.sleep(min(float(r.headers.get("retry-after") or 2**n), 30))
                continue
            raise err("unavailable", code, str(env.get("message") or "")[:200])
        raise err("unavailable", "LLMGW-502")
