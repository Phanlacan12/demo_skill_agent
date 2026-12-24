"""Luật phụ thuộc giữa các lớp (chỉ hướng vào trong) + nghiệp vụ thuần chạy không cần
HTTP."""

from __future__ import annotations

import ast
from pathlib import Path

from moi_truong_agent import nap_app
from urd_agent.domain import Document, Masker, Template, judge

PKG = Path(__file__).resolve().parents[1] / "urd_agent"
ALLOWED = {  # lớp → những gì được import (ngoài thư viện chuẩn)
    "domain": set(),
    "application": {"urd_agent.domain"},
    "infrastructure": {"urd_agent", "urd_agent.domain", "httpx"},
    "a2a": {
        "urd_agent",
        "urd_agent.application",
        "urd_agent.infrastructure",
        "fastapi",
        "fastapi.responses",
    },
}
THIRD_PARTY = {"httpx", "fastapi", "uvicorn", "starlette", "urd_agent"}


def imports(file: Path) -> set[str]:
    out = set()
    for node in ast.walk(ast.parse(file.read_text())):
        if isinstance(node, ast.ImportFrom) and node.module:
            out.add(node.module)
        elif isinstance(node, ast.Import):
            out.update(a.name for a in node.names)
    return {m for m in out if m.split(".")[0] in THIRD_PARTY}


def test_layers_depend_inward_only():
    for layer, allowed in ALLOWED.items():
        extra = imports(PKG / f"{layer}.py") - allowed
        assert not extra, f"{layer} không được import {extra}"


def test_domain_judges_without_io():
    doc = Document.parse(
        "# URD\n## 1. Giới thiệu\nan@vnpt.vn\n## 2. Phạm vi\n".encode(), "md"
    )
    tpl = Template.bundled(
        {
            "setId": "s",
            "version": "1",
            "recommendedBy": "Ban X",
            "sections": [
                {"code": "BM-01", "title": "Giới thiệu"},
                {
                    "code": "BM-02",
                    "title": "Phạm vi",
                    "guidance": "Trong / ngoài phạm vi.",
                },
            ],
        }
    )
    a, b = (judge(s, doc, tpl, Masker(), "0.2.0") for s in tpl.sections)
    assert a["verdict"] == "pass" and [e["quote"] for e in a["evidence"]] == [
        "1. Giới thiệu",
        "[EMAIL]",
    ]
    assert b["verdict"] == "fail" and b["fixSuggestion"] == (
        'Viết nội dung cho mục "Phạm vi": Trong / ngoài phạm vi. '
        "— Khuyến nghị bởi: Ban X."
    )


def test_card_yaml_matches_template():
    app = nap_app()

    tpl = app.load_yaml("bieu-mau-urd.yaml")
    decl = app.CARD.params["declaration"]
    assert (
        decl["criteriaSets"][0]["setId"]
        == decl["outputs"]["checklist"]["criteriaSetId"]
        == tpl["setId"]
    )
    assert (
        decl["agentVersion"] == app.VERSION
        and app.CARD.render("http://x")["supportedInterfaces"][0]["url"]
        == "http://x/a2a"
    )


def test_gateway_must_be_the_platform_one():
    import pytest
    from urd_agent.domain import AgentError
    from urd_agent.infrastructure import GatewayLlmFactory

    ex = {"gatewayUrl": "http://evil/x", "runToken": "t", "models": {"default": "m"}}
    with pytest.raises(AgentError, match="gateway của nền tảng"):
        GatewayLlmFactory("http://llm-gateway:9311").for_task(ex)
    assert (
        GatewayLlmFactory("http://llm-gateway:9311").for_task({}) is None
    )  # không có execution → chỉ luật
