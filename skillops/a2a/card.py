"""Agent Card A2A (A1) và phần khai báo của extension Agent Review.

Card của một agent skillops ghép từ hai nguồn (docs/chuan-hoa-a2a.md, H3):

- **phần khai báo** nằm trong skill (`a2a/agent-card.yaml`), được register và digest
  cùng skill: card đủ trường như agent mẫu của nền tảng (`check_declaration` kiểm lúc
  register), gồm cả định danh mặc định;
- **định danh** do người deploy quyết trong file project: `agentCode`,
  `agentVersion` (phiên bản hợp đồng mà nền tảng đăng ký), thay định danh trong skill.

`AgentCard.compose(declaration, agent_code, agent_version)` ghép hai phần; khoá
công khai (direct) và địa chỉ interface được điền lúc chạy.
"""

from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

import yaml

from skillops.a2a import EXT

IDENTITY_FIELDS = ("agentCode", "agentVersion")
MB = 1 << 20
# phần khai báo card của skill, nằm trong thư mục skill (register + digest cùng skill)
DECLARATION_FILE = Path("a2a") / "agent-card.yaml"
DIGEST_TAG = "declaration_digest"


def load_declaration(skill_dir: str | Path) -> dict[str, Any] | None:
    """Phần khai báo card của skill (`a2a/agent-card.yaml`); None nếu không có."""
    path = Path(skill_dir) / DECLARATION_FILE
    if not path.is_file():
        return None
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path} phải là mapping (Agent Card)")
    return data


@cache
def _sample_key() -> tuple[str, str]:
    """(keyId, JWK JSON) của một khoá mẫu, chỉ để kiểm khuôn card."""
    from skillops.a2a.envelope import DirectKey, generate_keypair

    key = DirectKey(generate_keypair()[0])
    return key.key_id, json.dumps(key.public_jwk)


def check_declaration(declaration: dict[str, Any]) -> list[str]:
    """Lỗi của a2a/agent-card.yaml theo schema AgentCard và về định danh.

    Kiểm đúng nội dung file: chỉ điền những gì skillops điền lúc chạy (địa chỉ, khoá
    công khai), không bù trường còn thiếu.
    """
    from skillops.a2a.schema import ContractSchema

    card = AgentCard(copy.deepcopy(declaration))
    try:
        identity = identity_errors(card)
    except KeyError as e:
        return [str(e)]
    if identity:
        return identity
    if slots := subject_errors(card):
        return slots
    if "direct" in card.llm_modes:
        key_id, jwk = _sample_key()
        card = card.with_direct_key(key_id, json.loads(jwk), cli_available=True)
    return ContractSchema().errors("AgentCard", card.render("http://kiem-tra/a2a"))


def subject_errors(card: AgentCard) -> list[str]:
    """Agent loại động (integration.mode: dynamic): đúng một ô tệp `purpose: subject`
    (đối tượng thẩm định). BE từ chối khai báo khác ("cần đúng một khe tệp purpose:
    subject"); schema JSON không diễn đạt được luật đếm này."""
    inner = card.params.get("declaration") or {}
    if (inner.get("integration") or {}).get("mode") != "dynamic":
        return []
    subjects = [
        str(i.get("key"))
        for i in inner.get("inputs") or []
        if i.get("kind") == "file" and i.get("purpose") == "subject"
    ]
    if len(subjects) == 1:
        return []
    return [
        "agent loại động cần đúng một khe tệp purpose: subject "
        f"(có {len(subjects)}: {', '.join(subjects) or 'không có'}); "
        "các ô còn lại dùng reference / criteria / template / other"
    ]


def identity_errors(card: AgentCard) -> list[str]:
    """Năm chỗ ghi định danh trong card phải có đủ và khớp nhau."""
    params = card.params
    inner = params.get("declaration") or {}
    places = {
        "agentCode": {
            "params.agentCode": params.get("agentCode"),
            "params.declaration.agentCode": inner.get("agentCode"),
        },
        "agentVersion": {
            "version": card.raw.get("version"),
            "params.agentVersion": params.get("agentVersion"),
            "params.declaration.agentVersion": inner.get("agentVersion"),
        },
    }
    errors = []
    for name, values in places.items():
        errors += [f"thiếu {where}" for where, value in values.items() if not value]
        if len({str(v) for v in values.values() if v}) > 1:
            errors.append(f"{name} không khớp nhau: {values}")
    return errors


def declaration_digest(declaration: dict[str, Any]) -> str:
    """sha256 của phần khai báo (JSON chuẩn hoá): cùng digest = cùng khai báo."""
    body = json.dumps(declaration, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(body.encode()).hexdigest()


@dataclass(frozen=True)
class AgentCard:
    """Card A2A; `params` là `AgentReviewExtension` mà nền tảng đọc."""

    raw: dict[str, Any]

    # ---------- dựng ----------
    @classmethod
    def compose(
        cls, declaration: dict[str, Any], agent_code: str, agent_version: str
    ) -> AgentCard:
        """Card từ phần khai báo của skill + định danh của project.

        Ghi `version`, `params.agentCode/agentVersion` và
        `params.declaration.agentCode/agentVersion`; khai báo đã có định danh khác
        thì định danh của project thắng.
        """
        card = copy.deepcopy(declaration)
        card["version"] = agent_version
        ext = cls._ext(card)
        params = ext.setdefault("params", {})
        params.update(agentCode=agent_code, agentVersion=agent_version)
        params.setdefault("apiVersion", "v1")
        decl = params.get("declaration")
        if isinstance(decl, dict):
            decl.update(agentCode=agent_code, agentVersion=agent_version)
        return cls(card)

    @staticmethod
    def _ext(card: dict[str, Any]) -> dict[str, Any]:
        """Extension `urn:agent-review:review:v1` của card (KeyError nếu thiếu)."""
        for ext in (card.get("capabilities") or {}).get("extensions") or []:
            if ext.get("uri") == EXT:
                return ext
        raise KeyError(f"Card thiếu capabilities.extensions[uri={EXT}]")

    # ---------- đọc ----------
    @property
    def params(self) -> dict[str, Any]:
        """`AgentReviewExtension` (params của extension Agent Review)."""
        return self._ext(self.raw)["params"]

    @property
    def code(self) -> str:
        """`agentCode`."""
        return str(self.params["agentCode"])

    @property
    def version(self) -> str:
        """`agentVersion`."""
        return str(self.params["agentVersion"])

    @property
    def declaration(self) -> dict[str, Any]:
        """`params.declaration` (AgentDeclaration)."""
        return dict(self.params.get("declaration") or {})

    @property
    def max_active(self) -> int:
        """`limits.maxActiveTasks`: số task chạy song song tối đa."""
        return int((self.params.get("limits") or {}).get("maxActiveTasks", 1))

    @property
    def max_request_bytes(self) -> int:
        """`limits.maxRequestBytes`: trần thân request /a2a (mặc định 256 KiB)."""
        limits = self.params.get("limits") or {}
        return int(limits.get("maxRequestBytes", 262144))

    @property
    def llm_modes(self) -> tuple[str, ...]:
        """`llmAccess.modes`; thiếu `llmAccess` = `[gateway]` (hợp đồng 1.2.0)."""
        access = self.params.get("llmAccess") or {}
        return tuple(access.get("modes") or ("gateway",))

    @property
    def direct_providers(self) -> tuple[str, ...]:
        """`llmAccess.direct.providerTypes`."""
        direct = (self.params.get("llmAccess") or {}).get("direct") or {}
        return tuple(direct.get("providerTypes") or ())

    def input_spec(self, key: str) -> dict[str, Any]:
        """Khai báo của ô input `key` trong `declaration.inputs` ({} nếu không có)."""
        for item in self.declaration.get("inputs") or []:
            if item.get("key") == key:
                return dict(item)
        return {}

    def max_bytes(self, key: str, default_mb: int = 50) -> int:
        """Trần cỡ của ô `key`: `maxMb` của tệp, hoặc `repo.maxMb` của ô kho mã."""
        spec = self.input_spec(key)
        repo = spec.get("repo") or {}
        mb = repo.get("maxMb") or spec.get("maxMb") or default_mb
        return int(mb) * MB

    @property
    def repo_input_key(self) -> str | None:
        """Ô input loại kho mã (`kind: repo`), nếu có."""
        for item in self.declaration.get("inputs") or []:
            if item.get("kind") == "repo":
                return str(item.get("key"))
        return None

    @property
    def digest(self) -> str:
        """Digest phần khai báo, bỏ định danh và phần điền lúc chạy."""
        card = copy.deepcopy(self.raw)
        card.pop("version", None)
        card.pop("supportedInterfaces", None)
        params = self._ext(card)["params"]
        for name in IDENTITY_FIELDS:
            params.pop(name, None)
            (params.get("declaration") or {}).pop(name, None)
        enc = ((params.get("llmAccess") or {}).get("direct") or {}).get(
            "credentialEncryption"
        ) or {}
        enc.pop("keyId", None)
        enc.pop("publicKeyJwk", None)
        return declaration_digest(card)

    # ---------- điền lúc chạy ----------
    def with_direct_key(
        self, key_id: str, public_jwk: dict[str, Any], cli_available: bool
    ) -> AgentCard:
        """Điền khoá công khai cho `llmAccess.direct.credentialEncryption`.

        Máy không có Claude CLI thì bỏ `claude_cli` khỏi providerTypes. Card không
        khai direct thì trả nguyên.
        """
        card = copy.deepcopy(self.raw)
        access = self._ext(card)["params"].get("llmAccess") or {}
        if "direct" not in (access.get("modes") or ()):
            return AgentCard(card)
        direct = access.setdefault("direct", {})
        enc = direct.setdefault("credentialEncryption", {"alg": "RSA-OAEP-256+A256GCM"})
        enc.update(keyId=key_id, publicKeyJwk=public_jwk)
        if not cli_available:
            direct["providerTypes"] = [
                p for p in direct.get("providerTypes") or [] if p != "claude_cli"
            ]
        direct.pop("selfCredential", None)  # ngừng dùng từ hợp đồng 1.5.0
        return AgentCard(card)

    def render(self, url: str, binding: str = "JSONRPC") -> dict[str, Any]:
        """Card để trả ở A1: một interface `{url, protocolBinding}`."""
        card = copy.deepcopy(self.raw)
        card["supportedInterfaces"] = [{"url": url, "protocolBinding": binding}]
        return card
