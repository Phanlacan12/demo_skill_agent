"""Cùng một bộ kiểm hợp đồng (skillops/a2a/conformance.py), ba agent chạy thật qua HTTP:

- `agent-urd-sample` của template: chứng minh bộ kiểm đúng với hợp đồng;
- một tiến trình agent urd-audit do skillops dựng (DeploymentApp);
- gateway của project, sau nó là hai bản build đang canary 50%.

Cả ba phải qua như nhau: BE không phân biệt được chúng.
"""

import json
import os
import socket
import subprocess
import sys
import threading
import time
from dataclasses import replace

import httpx
import pytest
import uvicorn
import yaml
from conftest import ROOT
from fake_anthropic import FakeAnthropic
from fakes import FakeRegistry, VersionFactory

from skillops.a2a.conformance import Client, Conformance, Target
from skillops.a2a.envelope import generate_keypair
from skillops.a2a.factory import DeploymentApp
from skillops.a2a.testing import CommandSpec
from skillops.config import AGENT_TAG, AgentConfig
from skillops.deploy.gateway import Gateway, GatewayApp
from skillops.deploy.project import ProjectLoader
from skillops.deploy.runtime import DeployRuntime
from skillops.deploy.state import DeployStatus, StateStore
from skillops.service import SkillService
from skillops.utils import ConfigSingleton

for name in ("docx", "openpyxl", "spylls"):
    pytest.importorskip(name)

SKILL = ROOT / "examples/tham-dinh-urd/phat-trien-skill/skills/v1/urd-audit"
SAMPLE = ROOT / "template_a2a/agent-urd-sample"
KEYS = ("khoa-hien-hanh-" + "a" * 32, "khoa-dang-xoay-" + "b" * 32)
AGENT = ("urd-audit", "1.0.0")
MODEL = "claude-sonnet-5-5"


def free_port():
    """Cổng trống trên 127.0.0.1."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_up(url):
    """Chờ /health trả 200."""
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try:
            if httpx.get(f"{url}/health").status_code == 200:
                return
        except httpx.TransportError:
            pass
        time.sleep(0.1)
    raise TimeoutError(url)


class Servers:
    """Các app FastAPI chạy bằng uvicorn ở luồng nền."""

    def __init__(self):
        """Chưa có server nào."""
        self.running = []

    def serve(self, app, port, health=""):
        """Bật app, chờ /health; trả địa chỉ."""
        config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
        server = uvicorn.Server(config)
        threading.Thread(target=server.run, daemon=True).start()
        self.running.append(server)
        url = f"http://127.0.0.1:{port}"
        wait_up(url + health)
        return url

    def stop(self):
        """Tắt hết."""
        for server in self.running:
            server.should_exit = True


@pytest.fixture
def servers():
    """Bộ chạy server của test."""
    s = Servers()
    yield s
    s.stop()


@pytest.fixture
def provider():
    """Nhà cung cấp AI giả."""
    p = FakeAnthropic().start()
    yield p
    p.close()


@pytest.fixture
def key_file(tmp_path):
    """Khoá bí mật của agent."""
    path = tmp_path / "agent-llm.pem"
    path.write_bytes(generate_keypair()[0])
    return path


@pytest.fixture
def urd_spec(tmp_path, provider):
    """Lệnh mẫu URD + SRS bịa."""
    from tao_mau import make

    urd, srs = make(tmp_path / "mau")
    llm = {"model": MODEL, "api_key": "sk-ant-thu", "base_url": provider.url}
    return CommandSpec({"urd": [urd], "srs": [srs]}, direct_llm=llm)


@pytest.fixture
def make_project(tmp_path, key_file):
    """Project có agent urd-audit, gateway ở một cổng trống."""

    def make(port):
        """ProjectConfig nạp từ YAML như người deploy."""
        a2a = {
            "agent_code": AGENT[0],
            "agent_version": AGENT[1],
            "max_active_tasks": 2,
            "api_keys": list(KEYS),
            "private_key_file": str(key_file),
        }
        data = {
            "project": "kiem-hop-dong",
            "redis_url": "redis://127.0.0.1:9/0",
            "gateway": {"host": "127.0.0.1", "port": port},
            "skills": {"urd-audit": {"a2a": a2a}},
        }
        path = tmp_path / "project.yaml"
        path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
        return ProjectLoader().load(path, env_file=False)

    return make


def build_app(project, version, deploy_id):
    """App của một bản build ghim version, agent lấy từ tag như prod."""
    agent = AgentConfig(
        cls="scripts/urd_audit_agent.py:UrdAuditAgent", model="claude-cli:sonnet"
    )
    tags = {AGENT_TAG: agent.to_tag()}
    cfg = project.serve_config("urd-audit")
    registry = FakeRegistry(
        [VersionFactory.make(version, tags)], pull_dir=SKILL, skill=cfg.skill
    )
    runtime = DeployRuntime(pin_version=version, deployment_id=deploy_id)
    ConfigSingleton.reset_all()  # mỗi bản build là một tiến trình riêng khi chạy thật
    return DeploymentApp(cfg, SkillService(cfg, registry, runtime))


def assert_conforms(target, spec, provider):
    """Mọi mục kiểm đều đạt; in bảng PASS / FAIL khi trượt."""
    results = Conformance(target, spec, provider.set_delay).run()
    table = "\n".join(map(str, results))
    print(table)
    assert all(r.ok for r in results), "\n" + table
    assert {r.code for r in results} >= {"A0", "A1", "A2", "A3", "A4", "B5"}


def test_sample_agent_of_the_template(tmp_path, provider, key_file):
    """Bộ kiểm qua với agent mẫu của nền tảng."""
    port = free_port()
    url = f"http://127.0.0.1:{port}"
    env = {
        **os.environ,
        "AR_API_KEY": KEYS[0],
        "AGENT_PUBLIC_URL": url,
        "AGENT_LLM_PRIVATE_KEY_FILE": str(key_file),
    }
    cmd = [sys.executable, "-m", "uvicorn", "app:app", "--port", str(port)]
    with open(tmp_path / "log", "wb") as log:
        with subprocess.Popen(cmd, cwd=SAMPLE, env=env, stdout=log, stderr=log) as proc:
            try:
                wait_up(url)
                urd = tmp_path / "urd.md"
                urd.write_text(
                    "# URD\n## 1. Phạm vi\nTrong phạm vi\n", encoding="utf-8"
                )
                llm = {"model": MODEL, "api_key": "sk-ant", "base_url": provider.url}
                spec = CommandSpec({"urd": [urd]}, direct_llm=llm)
                target = Target(url, KEYS[:1], ("agent-urd-sample", "0.6.0"))
                assert_conforms(target, spec, provider)
            finally:
                proc.terminate()


def test_urd_agent_process(make_project, servers, urd_spec, provider):
    """Tiến trình agent urd-audit của skillops."""
    port = free_port()
    project = make_project(port)
    app = build_app(project, 1, "v1-a")
    url = f"http://127.0.0.1:{port}"
    # công bố thẳng địa chỉ của tiến trình (không qua gateway)
    app.cfg = replace(app.cfg, a2a=replace(app.cfg.a2a, public_url=url))
    servers.serve(app.build(), port)
    assert_conforms(Target(url, KEYS, AGENT), urd_spec, provider)
    assert {r["authorization"] for r in provider.requests} == {None}
    assert "sk-ant-thu" in {r["key"] for r in provider.requests}


def test_gateway_during_canary(make_project, servers, urd_spec, provider):
    """Gateway có hai bản build, canary 50%: vẫn là một agent."""
    import fakeredis

    port = free_port()
    project = make_project(port)
    store = StateStore(project, client=fakeredis.FakeRedis(decode_responses=True))
    group = project.group("urd-audit")
    state = store.skill(group)
    store.register(group)
    for version, deploy_id in ((1, "v1-a"), (2, "v2-b")):
        app = build_app(project, version, deploy_id)
        build_port = free_port()
        url = servers.serve(app.build(), build_port)
        state.put_deploy(
            deploy_id,
            version=version,
            url=url,
            port=build_port,
            status=DeployStatus.LIVE,
        )
        if version == 1:
            state.set_stable(deploy_id, url, version)
        else:
            state.set_canary(deploy_id, url, version, 50)
        state.front.set_card(app.card.raw)
    gateway = Gateway(project, state=store, http=httpx.Client(timeout=30))
    base = f"http://127.0.0.1:{port}/urd-audit/1.0.0"
    servers.serve(GatewayApp(project, gateway).build(), port, "/urd-audit/1.0.0")
    assert_conforms(Target(base, KEYS, AGENT), urd_spec, provider)
    counts = [state.traffic.counts(d)[0] for d in ("v1-a", "v2-b")]
    assert all(counts), f"canary 50% mà một bản không nhận request: {counts}"


def test_claude_cli_token_stays_in_child_process(
    make_project, servers, urd_spec, tmp_path, monkeypatch
):
    """B5 claude_cli: token chỉ vào môi trường của tiến trình `claude`, không argv."""
    log = tmp_path / "calls.jsonl"
    cli = tmp_path / "bin" / "claude"
    cli.parent.mkdir()
    kiem_thu = ROOT / "examples/tham-dinh-urd/kiem-thu"
    cli.write_text(
        f"""#!{sys.executable}
import json, os, sys
sys.path.insert(0, {str(kiem_thu)!r})
from fake_anthropic import reply
prompt = sys.stdin.read()
seen = {{"argv": sys.argv[1:], "token": os.environ.get("CLAUDE_CODE_OAUTH_TOKEN")}}
with open({str(log)!r}, "a") as f:
    f.write(json.dumps(seen) + "\\n")
print(json.dumps({{"type": "result", "is_error": False, "total_cost_usd": 0,
    "session_id": os.urandom(6).hex(), "structured_output": {{"text": reply(prompt)}},
    "usage": {{"input_tokens": 7, "output_tokens": 3}}}}))
""",
        encoding="utf-8",
    )
    cli.chmod(0o755)
    monkeypatch.setenv("PATH", f"{cli.parent}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "dang-nhap-cua-may")
    port = free_port()
    app = build_app(make_project(port), 1, "v1-a")
    url = servers.serve(app.build(), port)
    token = "sk-ant-oat-cua-nen-tang"
    llm = {**urd_spec.direct_llm, "provider": "claude_cli", "api_key": token}
    spec = CommandSpec(urd_spec.inputs, direct_llm=llm)
    client = Client(Target(url, KEYS, AGENT), spec)
    try:
        run = client.run(client.command())
        assert run.state == "COMPLETED"
        doc = client.platform.read_json(f"{run.command_id}/result")
    finally:
        client.close()
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    assert {c["token"] for c in calls} == {token}
    assert not any(token in " ".join(c["argv"]) for c in calls)
    row = doc["usage"]["byModel"][0]
    assert len(set(row["requestIds"])) == row["calls"] == len(calls)


# ---------- agent doc-audit (examples/tham-dinh-sad-lld) ----------
DOC_SKILL = ROOT / "examples/tham-dinh-sad-lld/phat-trien-skill/skills/v1/doc-audit"
DOC_AGENT = ("doc-audit", "0.2.0")


@pytest.fixture
def doc_provider():
    """Nhà cung cấp AI giả trả AssessmentList cho đúng tiêu chí trong prompt."""
    pytest.importorskip("langgraph")
    from fake_anthropic_doc import FakeAnthropic as FakeDocAnthropic

    p = FakeDocAnthropic().start()
    yield p
    p.close()


def doc_app(tmp_path, key_file, port, model="offline", options=None, **extra):
    """DeploymentApp của agent doc-audit ghim bản 1, như tiến trình `deploy` dựng."""
    a2a = {
        "agent_code": DOC_AGENT[0],
        "agent_version": DOC_AGENT[1],
        "max_active_tasks": 2,
        "api_keys": list(KEYS),
        "private_key_file": str(key_file),
        "max_output_tokens": 16000,
        **extra,
    }
    data = {
        "project": "kiem-hop-dong-doc",
        "redis_url": "redis://127.0.0.1:9/0",
        "gateway": {"host": "127.0.0.1", "port": port},
        "skills": {"doc-audit": {"a2a": a2a}},
    }
    path = tmp_path / "project.yaml"
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    project = ProjectLoader().load(path, env_file=False)
    agent = AgentConfig(
        cls="scripts/doc_audit_agent.py:DocAuditAgent",
        model=model,
        options=options or {},
    )
    cfg = project.serve_config("doc-audit")
    registry = FakeRegistry(
        [VersionFactory.make(1, {AGENT_TAG: agent.to_tag()})],
        pull_dir=DOC_SKILL,
        skill=cfg.skill,
    )
    ConfigSingleton.reset_all()
    runtime = DeployRuntime(pin_version=1, deployment_id="v1-d")
    app = DeploymentApp(cfg, SkillService(cfg, registry, runtime))
    url = f"http://127.0.0.1:{port}"
    app.cfg = replace(app.cfg, a2a=replace(app.cfg.a2a, public_url=url))
    return app, url


def test_doc_audit_agent_process(tmp_path, key_file, servers, doc_provider):
    """Tiến trình agent doc-audit của skillops qua đúng bộ kiểm như agent mẫu và
    urd-audit.
    """
    from tao_bo_mau import make

    port = free_port()
    app, url = doc_app(tmp_path, key_file, port)
    servers.serve(app.build(), port)
    docs = make(tmp_path / "mau")
    llm = {"model": MODEL, "api_key": "sk-ant-thu", "base_url": doc_provider.url}
    spec = CommandSpec(
        {k: [v] for k, v in docs.items()}, options={"ma-du-an": "Mau"}, direct_llm=llm
    )
    assert_conforms(Target(url, KEYS, DOC_AGENT), spec, doc_provider)
    assert {r["authorization"] for r in doc_provider.requests} == {None}
    structured = [
        r
        for r in doc_provider.requests
        if (r["body"].get("output_config") or {}).get("format")
    ]
    assert structured, "pipeline gọi structured output (json_schema) qua ChatAnthropic"


FAKE_CLAUDE = """#!{python}
import json, sys
sys.path.insert(0, {kiem_thu!r})
from fake_doc_llm import answer
argv = sys.argv[1:]
schema = json.loads(argv[argv.index("--json-schema") + 1])
prompt = sys.stdin.read()
with open({log!r}, "a") as f:
    f.write(json.dumps(argv) + "\\n")
structured = "results" in json.dumps(schema)
out = answer("", prompt, structured)
data = out if structured else {{"text": out}}
print(json.dumps({{"is_error": False, "result": "", "structured_output": data,
                  "session_id": "s-1", "total_cost_usd": 0.0,
                  "usage": {{"input_tokens": 10, "output_tokens": 5}}}}))
"""


def test_doc_audit_deployed_with_claude_cli_of_the_machine(
    tmp_path, key_file, servers, monkeypatch
):
    """a2a.llm: agent: bản deploy chạy bằng ClaudeCliChatModel (agent.model claude-cli),
    lệnh của BE không mang directLlm vẫn COMPLETED; claude -p được gọi với cờ cách ly.
    """
    from tao_bo_mau import make

    from skillops.a2a.llm import FixedLlmFactory
    from skillops.claude_cli import ClaudeCliChatModel

    bin_dir, log = tmp_path / "bin", tmp_path / "claude-calls.jsonl"
    bin_dir.mkdir()
    exe = bin_dir / "claude"
    kiem_thu = str(ROOT / "examples/tham-dinh-sad-lld/kiem-thu")
    exe.write_text(
        FAKE_CLAUDE.format(python=sys.executable, kiem_thu=kiem_thu, log=str(log))
    )
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")

    port = free_port()
    cache = tmp_path / "llm-cache"  # cache của người viết skill, có trong tag build
    app, url = doc_app(
        tmp_path,
        key_file,
        port,
        "claude-cli:claude-sonnet-5-5",
        options={"cache_dir": str(cache)},
        llm="agent",
    )
    assert isinstance(app.env.llm_factory, FixedLlmFactory)
    assert isinstance(app.env.llm_factory.model, ClaudeCliChatModel)
    assert app.env.llm_factory.model.cache_dir is None  # service không lưu câu trả lời
    assert app.env.model_name == "claude-sonnet-5-5"
    servers.serve(app.build(), port)
    docs = make(tmp_path / "mau")
    spec = CommandSpec({k: [v] for k, v in docs.items()}, options={"ma-du-an": "Mau"})
    be = Client(Target(url, KEYS, DOC_AGENT), spec)
    try:
        run = be.run(be.command())
        assert run.state == "COMPLETED"
        result = be.platform.read_json(f"{run.command_id}/result")
        assert len(result["items"]) == 96
        calls = [json.loads(line) for line in log.read_text().splitlines()]
        assert result["usage"]["calls"] == len(calls) > 0
        assert result["usage"]["byModel"][0]["model"] == "claude-sonnet-5-5"
        assert {i["model"] for i in result["items"]} == {"claude-sonnet-5-5"}
        assert not cache.exists() or not any(cache.iterdir())  # không lưu tài liệu
        for argv in calls:
            assert argv[argv.index("--setting-sources") + 1] == ""
            assert (
                "--strict-mcp-config" in argv and argv[argv.index("--tools") + 1] == ""
            )
    finally:
        be.close()


def test_dynamic_agent_needs_exactly_one_subject():
    """BE từ chối agent động có 0 hoặc nhiều khe tệp subject: register chặn trước."""
    import copy

    from skillops.a2a.card import check_declaration, load_declaration

    decl = load_declaration(DOC_SKILL)
    assert check_declaration(decl) == []
    for purposes in (["subject"] * 3, ["reference"] * 3):
        bad = copy.deepcopy(decl)
        inputs = bad["capabilities"]["extensions"][0]["params"]["declaration"]["inputs"]
        for slot, purpose in zip(inputs, purposes):
            slot["purpose"] = purpose
        assert "đúng một khe tệp purpose: subject" in check_declaration(bad)[0]


def test_a2a_llm_mode_is_checked(tmp_path, key_file):
    """a2a.llm chỉ nhận direct | agent."""
    with pytest.raises(ValueError, match="llm"):
        doc_app(tmp_path, key_file, free_port(), llm="may-cua-toi")


# ---------- agent đối soát SRS ↔ code (examples/doi-soat-yeu-cau, v3) ----------
DOISOAT_SKILL = (
    ROOT / "examples/doi-soat-yeu-cau/phat-trien-skill/skills/v4/doi-soat-yeu-cau"
)
DOISOAT_MAU = ROOT / "examples/doi-soat-yeu-cau/kiem-thu/mau"
DOISOAT_AGENT = ("doi-soat-yeu-cau", "1.0.3")


@pytest.fixture
def doisoat_provider():
    """Nhà cung cấp AI giả trả JSON theo schema của từng bước đối soát."""
    from fake_anthropic_doisoat import FakeAnthropic as FakeDoiSoatAnthropic

    p = FakeDoiSoatAnthropic().start()
    yield p
    p.close()


def doisoat_app(tmp_path, key_file, port):
    """DeploymentApp của agent đối soát ghim bản 1, như tiến trình `deploy` dựng."""
    a2a = {
        "agent_code": DOISOAT_AGENT[0],
        "agent_version": DOISOAT_AGENT[1],
        "max_active_tasks": 2,
        "api_keys": list(KEYS),
        "private_key_file": str(key_file),
        "max_output_tokens": 8000,
    }
    data = {
        "project": "kiem-hop-dong-doisoat",
        "redis_url": "redis://127.0.0.1:9/0",
        "gateway": {"host": "127.0.0.1", "port": port},
        "skills": {"doi-soat-yeu-cau": {"a2a": a2a}},
    }
    path = tmp_path / "project.yaml"
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    project = ProjectLoader().load(path, env_file=False)
    agent = AgentConfig(
        cls="scripts/doi_soat_agent.py:DoiSoatAgent",
        model="offline",
        options={
            "graphify": False
        },  # CI không cần graphify; ca graphify thật: test_doi_soat_agent
    )
    cfg = project.serve_config("doi-soat-yeu-cau")
    registry = FakeRegistry(
        [VersionFactory.make(1, {AGENT_TAG: agent.to_tag()})],
        pull_dir=DOISOAT_SKILL,
        skill=cfg.skill,
    )
    ConfigSingleton.reset_all()
    runtime = DeployRuntime(pin_version=1, deployment_id="v1-ds")
    app = DeploymentApp(cfg, SkillService(cfg, registry, runtime))
    url = f"http://127.0.0.1:{port}"
    app.cfg = replace(app.cfg, a2a=replace(app.cfg.a2a, public_url=url))
    return app, url


def test_doi_soat_agent_process(tmp_path, key_file, servers, doisoat_provider):
    """Tiến trình agent đối soát qua đúng bộ kiểm như agent mẫu, urd-audit, doc-audit:
    BE gửi SRS + kho mã (archiveV2), khoá AI trong phong bì directLlm."""
    port = free_port()
    app, url = doisoat_app(tmp_path, key_file, port)
    servers.serve(app.build(), port)
    llm = {"model": MODEL, "api_key": "sk-ant-thu", "base_url": doisoat_provider.url}
    spec = CommandSpec(
        {"srs": [DOISOAT_MAU / "srs.json"]},
        repositories={"ho-so": DOISOAT_MAU / "code"},
        direct_llm=llm,
    )
    assert_conforms(Target(url, KEYS, DOISOAT_AGENT), spec, doisoat_provider)
    assert {r["authorization"] for r in doisoat_provider.requests} == {None}
    structured = [
        r
        for r in doisoat_provider.requests
        if (r["body"].get("output_config") or {}).get("format")
    ]
    assert structured, "agent gọi structured output (json_schema) qua ChatAnthropic"
