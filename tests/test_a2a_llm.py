"""LLM direct theo lượt (skillops/a2a/llm.py): phong bì, kết nối, usage, AGT-003/004.

Claude CLI giả ghi lại argv và biến đăng nhập nó nhận: token của lượt phải tới được
tiến trình con, đăng nhập của máy thì không.
"""

import json
import sys
import textwrap
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from langchain_anthropic import ChatAnthropic
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, LLMResult

from skillops.a2a.card import AgentCard
from skillops.a2a.core import A2ACore, State
from skillops.a2a.envelope import DirectKey, generate_keypair
from skillops.a2a.errors import AgentError
from skillops.a2a.io import PushNotifier
from skillops.a2a.llm import AUTH_ERRORS, DirectLlmFactory, UsageCallback
from skillops.a2a.runtime import BuildInfo, RunEnv, TaskExecutor
from skillops.a2a.schema import ContractSchema
from skillops.a2a.testing import FakePlatform
from skillops.a2a.usage import Usage
from skillops.agent import AgentFactory
from skillops.config import AgentConfig

DECLARATION = Path(__file__).parent / "data" / "a2a" / "agent-card.yaml"
AGENT = ("urd-test", "1.0.0")
KEY = DirectKey(generate_keypair()[0])
ITEM = {
    "criterionCode": "BM-01",
    "verdict": "pass",
    "reason": "Có mục phạm vi",
    "evidence": [{"location": "dòng 2", "quote": "Phạm vi", "citationValid": True}],
    "evidenceGrade": "B",
}


def direct_llm(provider="anthropic_api", secret="sk-ant-api-cua-luot", **extra):
    """directLlm hợp lệ cho lệnh, phong bì đóng bằng khoá công khai của agent."""
    exp = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    payload = {
        "apiKey": secret,
        "exp": exp,
        "agentCode": AGENT[0],
        "agentVersion": AGENT[1],
    }
    return {
        "providerType": provider,
        "model": "claude-sonnet-5-5",
        "modelAllowlist": ["claude-sonnet-5-5"],
        "maxOutputTokens": 4096,
        "baseUrl": "https://llm.example",
        "dataBoundary": "external_masked",
        "credential": payload,  # đóng lúc dựng lệnh (cần commandId)
        **extra,
    }


@pytest.fixture
def fake_cli(tmp_path, monkeypatch):
    """`claude` giả: trả JSON theo replies.json; ghi argv + biến đăng nhập nhận được."""
    state = tmp_path / "cli"
    state.mkdir()
    exe = state / "claude"
    exe.write_text(
        f"#!{sys.executable}\n" + textwrap.dedent(f"""
            import json, os, sys, pathlib
            d = pathlib.Path({str(state)!r})
            n = len(list(d.glob("call_*.json")))
            reply = json.loads((d / "replies.json").read_text())[n]
            (d / f"call_{{n}}.json").write_text(json.dumps({{
                "argv": sys.argv[1:],
                "oauth": os.environ.get("CLAUDE_CODE_OAUTH_TOKEN"),
                "apikey": os.environ.get("ANTHROPIC_API_KEY")}}))
            if reply == "auth":
                print(json.dumps({{"is_error": True, "result": "Invalid API key"}}))
            else:
                print(json.dumps({{"is_error": False, "session_id": f"sess-{{n}}",
                    "structured_output": reply, "total_cost_usd": 0.0,
                    "usage": {{"input_tokens": 11, "output_tokens": 7,
                               "cache_read_input_tokens": 5,
                               "cache_creation_input_tokens": 0}}}}))
            """),
        encoding="utf-8",
    )
    exe.chmod(0o755)
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "sk-ant-oat-cua-may-khong-duoc-lo")

    class Fake:
        """Điều khiển CLI giả."""

        path = str(exe)

        @staticmethod
        def reply(*replies):
            """Các câu trả lời lần lượt ("auth": báo lỗi đăng nhập)."""
            (state / "replies.json").write_text(json.dumps(replies), encoding="utf-8")

        @staticmethod
        def calls():
            """Các lần gọi đã ghi."""
            files = sorted(state.glob("call_*.json"), key=lambda p: int(p.stem[5:]))
            return [json.loads(p.read_text()) for p in files]

    return Fake


class Run:
    """Một deployment tối giản: card + SkillAgent + DirectLlmFactory + FakePlatform."""

    def __init__(self, tmp_path, cli_path):
        """Skill test có SKILL.md + scripts/."""
        skill = tmp_path / "skill"
        (skill / "scripts").mkdir(parents=True)
        (skill / "SKILL.md").write_text(
            "---\nname: kiem-urd\n---\nĐọc URD rồi trả items.\n", encoding="utf-8"
        )
        decl = yaml.safe_load(DECLARATION.read_text(encoding="utf-8"))
        card = AgentCard.compose(decl, *AGENT)
        self.platform = FakePlatform()
        self.agent = AgentFactory().build(skill, AgentConfig(model="offline"))
        env = RunEnv(
            card,
            BuildInfo("kiem-urd", 3, "d" * 64),
            llm_factory=DirectLlmFactory(KEY, cli_path=cli_path),
            auth_errors=AUTH_ERRORS,
        )
        executor = TaskExecutor(env, skill)
        self.core = A2ACore(
            card,
            lambda task: executor.run(self.agent, task),
            PushNotifier,
            start=lambda fn: fn(),
        )
        self.urd = tmp_path / "urd.md"
        self.urd.write_text("# URD\n## Phạm vi\nx\n", encoding="utf-8")

    def send(self, direct=None):
        """Một lượt; trả (commandId, callback cuối)."""
        cmd = self.platform.command(AGENT, {"urd": [self.urd]})
        if direct is not None:
            payload = {
                **direct["credential"],
                "commandId": cmd["correlation"]["commandId"],
            }
            cmd["directLlm"] = {**direct, "credential": KEY.seal(payload)}
        task = self.core.send_message(self.platform.send_params(cmd))
        return cmd["correlation"]["commandId"], self.platform.wait_final(task["id"], 20)


@pytest.fixture
def run(tmp_path, fake_cli):
    """Deployment tối giản dùng CLI giả."""
    r = Run(tmp_path, fake_cli.path)
    yield r
    r.platform.close()


def test_claude_cli_run_end_to_end(run, fake_cli):
    """claude_cli: deepagent chạy bằng token của lượt; usage có requestIds."""
    fake_cli.reply({"text": json.dumps({"items": [ITEM]}), "tool_calls": []})
    cid, final = run.send(direct_llm("claude_cli", secret="sk-ant-oat-cua-luot"))
    assert final["status"]["state"] == State.COMPLETED
    call = fake_cli.calls()[0]
    assert call["oauth"] == "sk-ant-oat-cua-luot" and call["apikey"] is None
    assert call["argv"][call["argv"].index("--model") + 1] == "claude-sonnet-5-5"
    doc = run.platform.read_json(f"{cid}/result")
    ContractSchema().check("ResultDocument", doc)
    row = doc["usage"]["byModel"][0]
    assert row["requestIds"] == ["sess-0"] and row["providerType"] == "claude_cli"
    assert (row["inputTokens"], row["cacheReadTokens"], row["outputTokens"]) == (
        11,
        5,
        7,
    )
    assert doc["items"][0]["model"] == "claude-sonnet-5-5"


def test_api_key_goes_to_anthropic_api_key(run, fake_cli):
    """Khoá API thường (không phải oauth) -> ANTHROPIC_API_KEY của tiến trình con."""
    fake_cli.reply({"text": json.dumps({"items": [ITEM]}), "tool_calls": []})
    run.send(direct_llm("claude_cli", secret="sk-ant-api-cua-luot"))
    call = fake_cli.calls()[0]
    assert call["apikey"] == "sk-ant-api-cua-luot" and call["oauth"] is None


def test_rejected_key_is_agt_003(run, fake_cli):
    """Nhà cung cấp từ chối khoá: FAILED, AGT-003 kèm userAction, có usage lần lỗi."""
    fake_cli.reply("auth")
    cid, final = run.send(direct_llm("claude_cli"))
    assert final["status"]["state"] == State.FAILED
    err = run.platform.read_json(f"{cid}/error.json")
    ContractSchema().check("ErrorDocument", err)
    assert err["messageCode"] == "AGT-003" and err["userAction"]
    assert err["usage"]["failedCalls"] == 1
    assert len(fake_cli.calls()) == 1  # lỗi đăng nhập không thử lại


@pytest.mark.parametrize(
    "direct, code",
    [
        (None, "AGT-004"),
        ({**direct_llm(), "providerType": "openai"}, "AGT-004"),
        ({**direct_llm(), "model": "claude-opus-5-5"}, "TASK-400"),
    ],
    ids=["no-direct", "provider", "allowlist"],
)
def test_unusable_connection(run, direct, code):
    """Thiếu kết nối / loại không nhận: AGT-004; model ngoài danh sách: TASK-400."""
    cid, final = run.send(direct)
    assert final["status"]["state"] == State.FAILED
    assert run.platform.read_json(f"{cid}/error.json")["messageCode"] == code


def test_anthropic_api_model_is_built_per_run():
    """anthropic_api: ChatAnthropic với khoá từ phong bì, baseUrl, trần token."""

    bind = {"commandId": "1", "agentCode": AGENT[0], "agentVersion": AGENT[1]}
    cred = KEY.seal({**direct_llm()["credential"], "commandId": "1"})
    ctx = SimpleNamespace(
        usage=Usage(),
        cmd=SimpleNamespace(bind=bind, direct_llm={**direct_llm(), "credential": cred}),
        report_usage=lambda: None,
    )
    model = DirectLlmFactory(KEY, max_output_tokens=2048)(ctx)
    assert isinstance(model, ChatAnthropic)
    assert model.anthropic_api_key.get_secret_value() == "sk-ant-api-cua-luot"
    assert model.max_tokens == 2048
    assert str(model.anthropic_api_url).startswith("https://llm.example")


def test_usage_callback_counts_success_and_failure():
    """UsageCallback: token theo quy ước hợp đồng (input không gồm cache), lần lỗi."""
    usage = Usage()
    cb = UsageCallback(usage, "anthropic_api", "m")
    msg = AIMessage(
        content="x",
        usage_metadata={
            "input_tokens": 120,
            "output_tokens": 30,
            "total_tokens": 150,
            "input_token_details": {"cache_read": 100, "cache_creation": 0},
        },
        response_metadata={"id": "msg_9", "model": "claude-sonnet-5-5"},
    )
    cb.on_chat_model_start({}, [], run_id=1)
    cb.on_llm_end(LLMResult(generations=[[ChatGeneration(message=msg)]]), run_id=1)
    cb.on_llm_error(RuntimeError("x"), run_id=2)
    doc = usage.to_dict()
    row = next(r for r in doc["byModel"] if r["model"] == "claude-sonnet-5-5")
    assert (row["inputTokens"], row["cacheReadTokens"], row["requestIds"]) == (
        20,
        100,
        ["msg_9"],
    )
    assert doc["failedCalls"] == 1


def test_auth_errors_cover_anthropic():
    """AUTH_ERRORS có lỗi xác thực của SDK anthropic và của Claude CLI."""
    names = {e.__name__ for e in AUTH_ERRORS}
    assert {
        "ClaudeCliAuthError",
        "AuthenticationError",
        "PermissionDeniedError",
    } <= names
    assert issubclass(AgentError, Exception)
