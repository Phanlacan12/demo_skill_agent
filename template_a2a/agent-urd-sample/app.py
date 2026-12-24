"""Gốc ghép (composition root) của agent-urd-sample: đọc môi trường + card +
bieu-mau-urd.yaml, nối domain → use case → hạ tầng → A2A.   Chạy: uvicorn app:app --port
8080   (AR_API_KEY, AGENT_PUBLIC_URL, LLM_GATEWAY_URL, AGENT_LLM_PRIVATE_KEY_FILE — có
thì bật chế độ gọi LLM trực tiếp; AGENT_CARD_FILE — card dùng khi chạy:
agent-card.yaml (mặc định, 0.6.0 chỉ direct) hoặc agent-card-gateway.yaml
(agent-urd-sample-gw, chỉ gateway))
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml
from fastapi import FastAPI
from urd_agent import EXT
from urd_agent.a2a import AgentCard, Settings, create_app
from urd_agent.application import AiLimits, ReviewUrd
from urd_agent.domain import Template
from urd_agent.infrastructure import (
    DirectKey,
    GatewayLlmFactory,
    GitRepoFetcher,
    PresignedObjectIO,
    claude_cli,
    cli_login,
)

HERE = Path(__file__).resolve().parent


def load_yaml(name: str) -> Any:
    return yaml.safe_load((HERE / name).read_text(encoding="utf-8"))


DIRECT_KEY = (
    DirectKey.from_env()
)  # khoá bí mật (Secret) mở directLlm.credential; None = chỉ gateway


def load_card(name: str) -> AgentCard:
    """Card từ tệp YAML cạnh app.py, điền khoá công khai (chế độ direct) theo môi trường
    lúc chạy."""
    return AgentCard(load_yaml(name)).with_llm_access(
        DIRECT_KEY.key_id if DIRECT_KEY else "",
        DIRECT_KEY.public_jwk if DIRECT_KEY else None,
        cli=bool(claude_cli()),
        cli_login=cli_login(),
    )


CARD = load_card(os.environ.get("AGENT_CARD_FILE", "agent-card.yaml"))
CODE, VERSION = CARD.code, CARD.version
__all__ = ["CARD", "CODE", "EXT", "VERSION", "app", "load_card"]


def build(card: AgentCard = CARD) -> FastAPI:
    """card: mặc định card của phiên bản này (agent-card.yaml); test truyền card khác để
    thử chế độ gateway."""
    settings = Settings(
        public_url=os.environ.get("AGENT_PUBLIC_URL", "http://localhost:8080").rstrip(
            "/"
        ),
        api_key=os.environ.get("AR_API_KEY", ""),
    )
    objects = PresignedObjectIO()
    template = Template.bundled(load_yaml("bieu-mau-urd.yaml"))
    limits = AiLimits(
        int(
            os.environ.get("AI_MAX_INPUT_CHARS", "0")
        ),  # 0 = mở theo ngữ cảnh model cho phép
        int(os.environ.get("AI_MAX_OUTPUT_TOKENS", "8192")),
    )
    llms = GatewayLlmFactory(
        os.environ.get("LLM_GATEWAY_URL", ""),
        limits.max_output_tokens,  # chỉ gateway nền tảng
        float(
            os.environ.get("AI_TIMEOUT_S", "960")
        ),  # claude_cli: gateway chờ tới 900 s (REST im lặng)
        direct_key=DIRECT_KEY,
        direct_providers=card.direct_providers,
        self_credential=card.self_credential,
        modes=card.llm_modes,
    )
    review = ReviewUrd(
        objects, GitRepoFetcher(objects), llms, template, card.version, limits
    )
    return create_app(settings, card, review)


app = build()
