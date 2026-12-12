"""Đóng gói một version skill (đã promote) thành đầu vào build image agent A2A: agent/build/.

    agent/build/skill/<name>/     nội dung skill kéo từ MLflow Skill Registry (đúng version N, MLflow đã kiểm digest)
    agent/build/skill.lock.json   version, digest, điểm eval, agentVersion — agent đọc khi chạy
    agent/build/agent-card.yaml   card render từ agent/agent-card.template.yaml, agentVersion = 1.N.0

Card được kiểm theo `$defs/AgentCard` của hợp đồng agent-a2a/v1 (agent/contract/a2a.schema.json) trước khi ghi.
Không import mlflow: pipeline.py lo phần Skill Registry.
"""

from __future__ import annotations

import copy
import json
import shutil
from pathlib import Path
from typing import Any

import yaml

from skillops.config import AGENT_CODE, INTEGRATION_CODE, ROOT

EXT = "urn:agent-review:review:v1"
AGENT_DIR = ROOT / "agent"
BUILD_DIR = AGENT_DIR / "build"
TEMPLATE = AGENT_DIR / "agent-card.template.yaml"
SCHEMA = AGENT_DIR / "contract" / "a2a.schema.json"
# Giá trị điền tạm để kiểm schema: url và khoá công khai chỉ có lúc agent chạy
_PROBE_URL = "http://agent-probe:8080/a2a"
_PROBE_JWK = {"kty": "RSA", "n": "A" * 512, "e": "AQAB", "kid": "probe"}


class CardError(ValueError):
    """Card không đúng hợp đồng."""


def _params(card: dict[str, Any]) -> dict[str, Any]:
    return next(e for e in card["capabilities"]["extensions"] if e["uri"] == EXT)["params"]


def render_card(template: dict[str, Any], *, agent_version: str, changelog: str, eval_config: str) -> dict[str, Any]:
    """Card của một phiên bản agent từ khuôn: chỉ đổi version / agentVersion / changelog / eval.config."""
    card = copy.deepcopy(template)
    params = _params(card)
    decl = params["declaration"]
    if params["agentCode"] != AGENT_CODE or decl["agentCode"] != AGENT_CODE:
        raise CardError(f"agentCode của khuôn card phải là {AGENT_CODE}")
    if decl["integration"]["code"] != INTEGRATION_CODE:
        raise CardError(f"integration.code của khuôn card phải là {INTEGRATION_CODE}")
    card["version"] = params["agentVersion"] = decl["agentVersion"] = agent_version
    decl["integration"]["changelog"] = changelog[:2000]
    decl["eval"]["config"] = eval_config[:256]
    if not decl["integration"]["changelog"]:
        decl["integration"].pop("changelog")
    return card


def validate_card(card: dict[str, Any], schema_path: Path = SCHEMA) -> None:
    """Kiểm card theo $defs/AgentCard (điền tạm url + khoá công khai như lúc agent chạy). Sai → CardError."""
    from jsonschema import Draft202012Validator  # import trễ: chỉ cần khi đóng gói / test

    probe = copy.deepcopy(card)
    for itf in probe["supportedInterfaces"]:
        itf["url"] = _PROBE_URL
    access = _params(probe).get("llmAccess") or {}
    if "direct" in access.get("modes", []):
        access["direct"]["credentialEncryption"].update(keyId="probe", publicKeyJwk=_PROBE_JWK)
    bundle = json.loads(schema_path.read_text(encoding="utf-8"))
    errors = sorted(
        Draft202012Validator({**bundle, "$ref": "#/$defs/AgentCard"}).iter_errors(probe), key=lambda e: list(e.path)
    )
    if errors:
        lines = [f"{'/'.join(map(str, e.path)) or '<card>'}: {e.message}" for e in errors[:10]]
        raise CardError("Card không đúng hợp đồng agent-a2a/v1:\n" + "\n".join(lines))
    if _params(probe).get("wires"):
        raise CardError("Card khai wires (LLM gateway) nhưng agent chỉ dùng cách direct")


def eval_config(uri: str, digest: str, tags: dict[str, str]) -> str:
    parts = [uri, f"digest={digest[:16]}"]
    parts += [f"{k}={tags[k]}" for k in ("accuracy", "valid_json_rate") if k in tags]
    if tags.get("eval_run_id"):
        parts.append(f"eval_run={tags['eval_run_id'][:16]}")
    return " ".join(parts)


def write_bundle(skill_dir: Path, lock: dict[str, Any], card: dict[str, Any], build_dir: Path = BUILD_DIR) -> Path:
    """Ghi lại toàn bộ build_dir (xoá bản cũ): skill/<name>/, skill.lock.json, agent-card.yaml."""
    if build_dir.exists():
        shutil.rmtree(build_dir)
    shutil.copytree(
        skill_dir, build_dir / "skill" / lock["name"], ignore=shutil.ignore_patterns("__pycache__", "*.pyc")
    )
    (build_dir / "skill.lock.json").write_text(json.dumps(lock, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    header = (
        f"# SINH TỰ ĐỘNG bởi `python pipeline.py package --version {lock['registryVersion']}` từ "
        "agent/agent-card.template.yaml — không sửa tay.\n"
    )
    body = yaml.safe_dump(card, allow_unicode=True, sort_keys=False, width=120)
    (build_dir / "agent-card.yaml").write_text(header + body, encoding="utf-8")
    return build_dir


def load_template(path: Path = TEMPLATE) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))
