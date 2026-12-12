"""Gốc ghép (composition root) của agent A2A `agent-phan-loai-van-ban` (hợp đồng Agent Review agent-a2a/v1 1.8.0).

Đọc môi trường + card + skill đóng sẵn (agent/build/, do `python pipeline.py package --version N` tạo), nối
use case → hạ tầng → A2A.   Chạy: uvicorn app:app --host 0.0.0.0 --port 8080   (trong thư mục agent/)

Biến môi trường:
  AR_API_KEY, AR_API_KEY_NEXT   khoá X-API-Key của phiên bản agent (khoá thứ hai: khi đổi khoá)
  AGENT_PUBLIC_URL              địa chỉ nền tảng gọi agent, vd http://agent-phan-loai-van-ban-1-3-0:8080
  AGENT_LLM_PRIVATE_KEY_FILE    khoá RSA bí mật (≥ 3072 bit) mở directLlm.credential — bắt buộc (card chỉ direct)
  AGENT_LLM_KEY_ID              keyId (tuỳ chọn; mặc định JWK thumbprint)
  AGENT_BUILD_DIR               thư mục build (mặc định ./build cạnh app.py)
  AI_TIMEOUT_S                  thời gian chờ mỗi lời gọi Anthropic (mặc định 120)
  AI_MAX_OUTPUT_TOKENS          trần token ra mỗi lời gọi (mặc định 8192, còn bị chặn bởi directLlm.maxOutputTokens)
  AI_MAX_INPUT_CHARS            số ký tự đầu mỗi văn bản gửi AI (mặc định 8000)
  AI_MAX_STEPS                  trần số bước graph deepagents mỗi văn bản (mặc định 50)
  AI_PRICES_JSON                bảng giá USD / triệu token theo model, để tự giữ limits.costCapUsd (tuỳ chọn)
                                vd {"claude-sonnet-5-5": {"input": 3, "output": 15,
                                                          "cacheRead": 0.3, "cacheWrite": 3.75}}
  LOG_LEVEL, LOG_FORMAT         chuẩn log của skillops (mặc định INFO, json)
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
if str(HERE.parent) not in sys.path:  # chạy từ agent/ (image: /app/agent) vẫn import được skillops ở thư mục cha
    sys.path.insert(0, str(HERE.parent))

# Dữ liệu tài liệu không được rời agent ngoài lời gọi B5: tắt mọi tracing của LangChain / LangSmith.
for _var in ("LANGSMITH_TRACING", "LANGCHAIN_TRACING_V2", "LANGCHAIN_TRACING"):
    os.environ[_var] = "false"
os.environ.setdefault("LOG_LEVEL", "INFO")
os.environ.setdefault("LOG_FORMAT", "json")

# pylint: disable=wrong-import-position
import yaml  # noqa: E402
from fastapi import FastAPI  # noqa: E402

from skillops.a2a.application import ClassifyDocs, SkillBundle, Tuning  # noqa: E402
from skillops.a2a.infrastructure import DirectKey, PresignedObjectIO  # noqa: E402
from skillops.a2a.llm import DirectModels  # noqa: E402
from skillops.a2a.protocol import AgentCard, Settings, create_app  # noqa: E402
from skillops.utils import get_logger, setup_logging  # noqa: E402

# pylint: enable=wrong-import-position

log = get_logger("agent")


def build_dir() -> Path:
    return Path(os.environ.get("AGENT_BUILD_DIR") or HERE / "build")


def load_card(key: DirectKey | None, path: Path | None = None) -> AgentCard:
    raw = yaml.safe_load((path or build_dir() / "agent-card.yaml").read_text(encoding="utf-8"))
    return AgentCard(raw).with_llm_access(key.key_id if key else "", key.public_jwk if key else None)


def prices() -> dict[str, Any]:
    raw = os.environ.get("AI_PRICES_JSON", "").strip()
    return json.loads(raw) if raw else {}


def build(key: DirectKey | None = None) -> FastAPI:
    """key: mặc định đọc AGENT_LLM_PRIVATE_KEY_FILE; test truyền khoá sinh tạm."""
    setup_logging(os.environ.get("LOG_LEVEL"), os.environ.get("LOG_FORMAT"))
    key = key or DirectKey.from_env()
    if key is None:
        raise RuntimeError(
            "Thiếu AGENT_LLM_PRIVATE_KEY_FILE: agent chỉ khai llmAccess [direct], "
            "cần khoá RSA để mở khoá AI nền tảng giao"
        )
    card = load_card(key)
    skill = SkillBundle.load(build_dir())
    if card.version != skill.agent_version:
        raise RuntimeError(f"agentVersion của card ({card.version}) khác skill.lock.json ({skill.agent_version})")
    settings = Settings(
        public_url=os.environ.get("AGENT_PUBLIC_URL", "http://localhost:8080").rstrip("/"),
        api_keys=tuple(k for k in (os.environ.get("AR_API_KEY", ""), os.environ.get("AR_API_KEY_NEXT", "")) if k),
    )
    if not settings.api_keys:
        log.warning("agent.no_api_key", "Chưa đặt AR_API_KEY: mọi lời gọi /a2a sẽ bị 401")
    models = DirectModels(
        key,
        providers=card.direct_providers,
        max_output_tokens=int(os.environ.get("AI_MAX_OUTPUT_TOKENS", "8192")),
        timeout=float(os.environ.get("AI_TIMEOUT_S", "120")),
    )
    tuning = Tuning(
        max_input_chars=int(os.environ.get("AI_MAX_INPUT_CHARS", "8000")),
        max_steps=int(os.environ.get("AI_MAX_STEPS", "50")),
        prices=prices(),
    )
    use_case = ClassifyDocs(PresignedObjectIO(max_bytes=tuning.max_input_bytes), models, skill, tuning)
    log.info(
        "agent.startup",
        "Agent A2A khởi động",
        agent_code=card.code,
        agent_version=card.version,
        skill=skill.uri,
        key_id=key.key_id,
    )
    return create_app(settings, card, use_case)


# AGENT_NO_AUTOBUILD=1: test import module rồi tự gọi build(key) với khoá sinh tạm
app = None if os.environ.get("AGENT_NO_AUTOBUILD") == "1" else build()
