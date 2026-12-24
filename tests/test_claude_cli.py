"""SkillSpec, 2 nhánh SkillAgent (API / Claude CLI), allowed-tools, ClaudeCliChatModel.

Nhánh Claude CLI chạy với một lệnh `claude` giả (script Python): lần lượt trả các
câu trả lời dựng sẵn và ghi lại tham số + prompt của mỗi lời gọi.
"""

import json
import shutil
import textwrap
from types import SimpleNamespace

import pytest
from conftest import SKILLS
from fakes import FakeCli
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from pydantic import BaseModel

from skillops.agent import (
    AgentFactory,
    ApiSkillAgent,
    ClaudeCliSkillAgent,
    SkillAgent,
    SkillSpec,
)
from skillops.claude_cli import ClaudeCli, ClaudeCliChatModel, CliOptions
from skillops.config import AgentConfig
from skillops.offline_model import OfflineSkillModel

SCRIPT = "/skills/phan-loai-van-ban/scripts/phan_loai.py"
TEXT = "Báo cáo sự cố phần mềm eOffice không gửi được văn bản"


def skill_with(tmp_path, **frontmatter):
    """Bản sao skill phan-loai-van-ban v3, thay/thêm khóa frontmatter của SKILL.md."""
    dst = tmp_path / "phan-loai-van-ban"
    shutil.copytree(SKILLS["v3"], dst)
    md = dst / "SKILL.md"
    head, body = md.read_text(encoding="utf-8").split("\n---\n", 1)
    lines = [ln for ln in head.splitlines() if ln.split(":")[0] not in frontmatter]
    lines += [f"{k}: {v}" for k, v in frontmatter.items() if v is not None]
    md.write_text("\n".join(lines) + "\n---\n" + body, encoding="utf-8")
    return dst


@pytest.fixture
def fake_claude(tmp_path):
    """Lệnh `claude` giả: trả lần lượt các structured_output trong replies.json."""
    state = tmp_path / "fake"
    state.mkdir()
    script = textwrap.dedent(f"""
            import json, sys, pathlib
            d = pathlib.Path({str(state)!r})
            n = len(list(d.glob("call_*.json")))
            replies = json.loads((d / "replies.json").read_text())
            (d / f"call_{{n}}.json").write_text(json.dumps(
                {{"argv": sys.argv[1:], "prompt": sys.stdin.read()}}))
            print(json.dumps({{"is_error": False, "result": "",
                              "total_cost_usd": 0.01,
                              "structured_output": replies[n]}}))
            """)
    return FakeCli(state, script)


def arg(argv, flag):
    """Giá trị đứng sau flag trong argv."""
    return argv[argv.index(flag) + 1]


# ---------- SkillSpec ----------
@pytest.mark.parametrize(
    "raw, expected",
    [
        ("read_file execute", ("read_file", "execute")),
        ("Read Grep Bash(python:*)", ("read_file", "grep", "execute")),
        ("Bash(python scripts/x.py *), Glob", ("read_file", "execute", "glob")),
        (["execute", "WebFetch"], ("read_file", "execute")),  # tool lạ bị bỏ
    ],
)
def test_skill_spec_tools(raw, expected):
    """allowed-tools (tên deepagent / Claude Code) -> tool deepagent, có read_file."""
    assert SkillSpec.tool_names(raw) == expected


def test_skill_spec_load(tmp_path):
    """Đọc name, model, allowed-tools từ frontmatter; không khai báo -> None."""
    spec = SkillSpec.load(skill_with(tmp_path, model="haiku"))
    assert spec == SkillSpec("phan-loai-van-ban", "haiku", ("read_file", "execute"))
    assert SkillSpec.load(SKILLS["v3"]).model is None


# ---------- chọn nhánh ----------
def test_branch_dispatch(tmp_path, fake_claude):
    """SkillAgent(...) chọn nhánh theo agent.model; model từ config hoặc SKILL.md."""
    skill = skill_with(tmp_path, model="haiku")
    offline = SkillAgent(skill, AgentConfig())
    assert isinstance(offline, ApiSkillAgent) and isinstance(offline, SkillAgent)
    assert isinstance(offline.model, OfflineSkillModel)

    opts = {"cli_path": fake_claude.path}
    cli = SkillAgent(skill, AgentConfig(model="claude-cli:opus", options=opts))
    assert isinstance(cli, ClaudeCliSkillAgent) and cli.model.model == "opus"
    from_skill = AgentFactory().build(
        skill, AgentConfig(model="claude-cli", options=opts)
    )
    assert isinstance(from_skill, ClaudeCliSkillAgent)
    assert from_skill.model_name == "haiku"
    # SKILL.md không có model -> model mặc định của tài khoản (không truyền --model)
    assert SkillAgent(SKILLS["v3"], AgentConfig(model="claude-cli")).model_name is None

    with pytest.raises(ValueError, match="không khai báo `model`"):
        SkillAgent(SKILLS["v3"], AgentConfig(model="api"))


# ---------- allowed-tools ----------
def test_allowed_tools_filter(tmp_path, monkeypatch):
    """Model chỉ thấy tool trong allowed-tools; không khai báo thì thấy mọi tool."""
    seen = []
    orig = OfflineSkillModel.bind_tools

    def bind_tools(self, tools, **kw):
        seen.append(sorted(t.name if hasattr(t, "name") else t["name"] for t in tools))
        return orig(self, tools, **kw)

    monkeypatch.setattr(OfflineSkillModel, "bind_tools", bind_tools)
    res = SkillAgent(skill_with(tmp_path), AgentConfig()).invoke(TEXT)
    assert res.output["don_vi"] == "Phòng Kỹ thuật - CNTT"
    assert seen and all(s == ["execute", "read_file"] for s in seen)

    seen.clear()
    skill = skill_with(tmp_path / "all", **{"allowed-tools": None})
    SkillAgent(skill, AgentConfig()).invoke(TEXT)
    assert {"grep", "task", "write_file"} <= set(seen[0])


# ---------- nhánh Claude CLI, chạy cả vòng deepagent ----------
def test_claude_cli_agent_end_to_end(tmp_path, fake_claude):
    """Deepagent + `claude -p`: đọc SKILL.md, chạy script thật trong sandbox, trả JSON.

    Tool call tới tool không có trong allowed-tools bị từ chối, không chạy.
    """
    fake_claude.reply(
        {
            "text": "",
            "tool_calls": [
                {
                    "name": "read_file",
                    "args": {"file_path": "/skills/phan-loai-van-ban/SKILL.md"},
                }
            ],
        },
        {
            "text": "",
            "tool_calls": [
                {"name": "write_file", "args": {"file_path": "/x.txt", "content": "x"}}
            ],
        },
        {
            "text": "",
            "tool_calls": [
                {
                    "name": "execute",
                    "args": {"command": f"python {SCRIPT} --text '{TEXT}'"},
                }
            ],
        },
        {
            "text": '{"don_vi": "Phòng Kỹ thuật - CNTT", "ly_do": "sự cố"}',
            "tool_calls": [],
        },
    )
    skill = skill_with(tmp_path, model="haiku")
    cfg = AgentConfig(model="claude-cli", options={"cli_path": fake_claude.path})
    res = AgentFactory().build(skill, cfg).invoke(TEXT)
    assert res.output == {"don_vi": "Phòng Kỹ thuật - CNTT", "ly_do": "sự cố"}

    calls = fake_claude.calls()
    assert len(calls) == 4
    argv = calls[0]["argv"]
    assert arg(argv, "--model") == "haiku" and arg(argv, "--tools") == ""
    assert "--no-session-persistence" in argv
    schema = json.loads(arg(argv, "--json-schema"))
    names = {
        b["properties"]["name"]["const"]
        for b in schema["properties"]["tool_calls"]["items"]["anyOf"]
    }
    assert names == {"read_file", "execute"}
    assert "/skills/phan-loai-van-ban/SKILL.md" in arg(argv, "--system-prompt")
    assert TEXT in calls[0]["prompt"]
    # lượt 2 thấy nội dung SKILL.md; lượt 3 thấy write_file bị từ chối
    assert "[tool_result" in calls[1]["prompt"] and "phan_loai.py" in calls[1]["prompt"]
    assert "không được skill cho phép" in calls[2]["prompt"]
    assert (
        '"don_vi": "Phòng Kỹ thuật - CNTT"' in calls[3]["prompt"]
    )  # output của script


# ---------- ClaudeCliChatModel / ClaudeCli ----------
def test_chat_model_render_and_turn(fake_claude):
    """Hội thoại -> (system, prompt); câu trả lời -> AIMessage có tool_calls hợp lệ."""
    msgs = [
        SystemMessage("SYS"),
        HumanMessage("hỏi"),
        AIMessage("", tool_calls=[{"name": "ls", "args": {"path": "/"}, "id": "c1"}]),
        ToolMessage("a.txt", tool_call_id="c1", name="ls"),
    ]
    system, prompt = ClaudeCliChatModel.render(msgs)
    assert system == "SYS"
    assert (
        "[user]\nhỏi" in prompt and '[tool_call id=c1 name=ls] {"path": "/"}' in prompt
    )
    assert "[tool_result id=c1 name=ls]\na.txt" in prompt

    fake_claude.reply(
        {
            "text": "xem",
            "tool_calls": [
                {"name": "ls", "args": {"path": "/"}},
                {"name": "khong_co", "args": {}},
            ],
        },
    )
    model = ClaudeCliChatModel(model="sonnet", cli_path=fake_claude.path)

    def ls(path: str) -> str:
        """Liệt kê thư mục."""
        return path

    out = model.bind_tools([ls]).invoke(msgs)
    assert out.content == "xem"
    assert [c["name"] for c in out.tool_calls] == ["ls", "khong_co"]
    assert all(c["id"].startswith("call_") for c in out.tool_calls)
    assert out.response_metadata["cost_usd"] == 0.01 and model.total_cost_usd == 0.01
    assert "# Gọi tool" in arg(fake_claude.calls()[0]["argv"], "--system-prompt")


def test_chat_model_stream_is_one_chunk(fake_claude):
    """stream: cả câu trả lời trong một chunk (LangChain thêm chunk rỗng đánh dấu
    cuối), gộp lại có cùng nội dung, tool call và metadata như invoke."""
    fake_claude.reply({"text": "xem", "tool_calls": [{"name": "ls", "args": {"p": 1}}]})
    model = ClaudeCliChatModel(model="sonnet", cli_path=fake_claude.path)
    chunks = list(model.stream([HumanMessage("hỏi")]))
    assert [c.content for c in chunks if c.content] == ["xem"]
    out = sum(chunks[1:], chunks[0])
    assert out.content == "xem"
    assert [(c["name"], c["args"]) for c in out.tool_calls] == [("ls", {"p": 1})]
    assert out.response_metadata["cost_usd"] == 0.01


def test_claude_cli_cache_and_errors(tmp_path, fake_claude):
    """Lời gọi giống nhau lấy từ cache; CLI báo lỗi -> RuntimeError sau khi thử lại."""
    fake_claude.reply({"a": 1}, {"a": 2})
    options = CliOptions(cli_path=fake_claude.path)
    cli = ClaudeCli("sonnet", options=options, cache_dir=tmp_path / "c")
    assert cli.call("S", "P", {"type": "object"}) == {"a": 1}
    assert cli.call("S", "P", {"type": "object"}) == {"a": 1}
    assert cli.last_cost_usd == 0.0 and len(fake_claude.calls()) == 1
    with pytest.raises(RuntimeError, match="lỗi"):
        ClaudeCli.parse('{"is_error": true, "result": "Not logged in"}')
    assert ClaudeCli.parse('{"result": "kq: {\\"b\\": 2}"}') == ({"b": 2}, 0.0)
    bad = ClaudeCli(options=CliOptions(cli_path=str(tmp_path / "khong-co"), retries=2))
    with pytest.raises(RuntimeError, match="sau 2 lần"):
        bad.call("S", "P", {})


def test_token_usage_includes_prompt_cache():
    """usage của claude -p -> usage_metadata: input gồm cả cache read / creation."""
    raw = {
        "input_tokens": 2,
        "cache_creation_input_tokens": 2480,
        "cache_read_input_tokens": 649,
        "output_tokens": 4,
    }
    assert ClaudeCli.token_usage(raw) == {
        "input_tokens": 3131,
        "output_tokens": 4,
        "total_tokens": 3135,
        "input_token_details": {"cache_read": 649, "cache_creation": 2480},
    }
    assert ClaudeCli.token_usage(None) is None


def test_old_cache_entry_is_refreshed_once(tmp_path, monkeypatch):
    """File cache cũ (chỉ có kết quả): gọi lại để có token, sau đó lấy từ cache."""
    import subprocess

    cli = ClaudeCli("sonnet", cache_dir=tmp_path)
    key = cli.cache_file("sys", "prompt", {"type": "object"})
    key.write_text(json.dumps({"text": "cũ"}), "utf-8")
    calls = []

    def fake_run(cmd, **kw):
        """subprocess.run giả: ghi lệnh + prompt, trả kết quả mới kèm usage."""
        calls.append((cmd[0], kw["input"]))
        out = {
            "is_error": False,
            "structured_output": {"text": "mới"},
            "total_cost_usd": 0.01,
            "usage": {"input_tokens": 5, "output_tokens": 2},
        }
        return SimpleNamespace(stdout=json.dumps(out), stderr="", returncode=0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert cli.call("sys", "prompt", {"type": "object"}) == {"text": "mới"}
    assert cli.last_usage["total_tokens"] == 7 and not cli.last_cached
    assert cli.call("sys", "prompt", {"type": "object"}) == {"text": "mới"}
    assert cli.last_cached and cli.last_usage["total_tokens"] == 7
    assert cli.last_cost_usd == 0.0 and calls == [("claude", "prompt")]


# ---------- structured output (with_structured_output) ----------
class _Verdict(BaseModel):
    """Schema đầu ra mẫu."""

    code: str
    ok: bool


def test_structured_output_uses_json_schema(fake_claude):
    """with_structured_output: gửi --json-schema của schema, trả lớp pydantic; usage
    theo đúng lời gọi.
    """
    fake_claude.reply({"code": "A-01", "ok": True})
    llm = ClaudeCliChatModel(model="sonnet", cli_path=fake_claude.path)
    out = llm.with_structured_output(
        _Verdict, include_raw=True, method="json_schema"
    ).invoke([("system", "Bạn chấm."), ("human", "Chấm A-01")])
    assert (
        out["parsed"] == _Verdict(code="A-01", ok=True) and out["parsing_error"] is None
    )
    assert out["raw"].additional_kwargs["structured_output"] == {
        "code": "A-01",
        "ok": True,
    }
    (call,) = fake_claude.calls()
    assert (
        json.loads(arg(call["argv"], "--json-schema")) == _Verdict.model_json_schema()
    )
    assert arg(call["argv"], "--system-prompt") == "Bạn chấm."
    assert "Chấm A-01" in call["prompt"]


def test_structured_output_parse_error_is_returned(fake_claude):
    """include_raw=True: câu trả lời sai schema thành parsing_error, không ném."""
    fake_claude.reply({"code": "A-01"}, {"code": "A-01"})
    llm = ClaudeCliChatModel(model="sonnet", cli_path=fake_claude.path)
    out = llm.with_structured_output(_Verdict, include_raw=True).invoke("x")
    assert out["parsed"] is None and out["parsing_error"] is not None
    with pytest.raises(Exception):
        llm.with_structured_output(_Verdict).invoke("x")


def test_structured_output_usage_per_call_across_threads(fake_claude):
    """Nhiều luồng dùng chung một model (pipeline doc-audit chấm các lô song song): lời
    gọi nào
    cũng nhận đúng usage của nó, không đọc `last_usage` dùng chung."""
    from concurrent.futures import ThreadPoolExecutor

    fake_claude.reply(*[{"code": "A-01", "ok": True}] * 12)
    llm = ClaudeCliChatModel(model="sonnet", cli_path=fake_claude.path)
    chain = llm.with_structured_output(_Verdict, include_raw=True)
    with ThreadPoolExecutor(3) as pool:
        outs = list(pool.map(lambda i: chain.invoke(f"q{i}"), range(6)))
    assert all(o["parsed"] == _Verdict(code="A-01", ok=True) for o in outs)
    assert all(o["raw"].response_metadata["cost_usd"] == 0.01 for o in outs)
