"""Smoke khi deploy và eval theo đường prod A2A (Pha 6): lệnh mẫu qua nền tảng giả.

SmokeRunner gửi lệnh mẫu vào một app agent thật (DeploymentApp); eval.mode=a2a chạy
từng mẫu goldset như một lượt A2A rồi chấm bằng verdict_accuracy / a2a_result_valid.
"""

import io
import json
import shutil
import tarfile
from dataclasses import replace

import httpx
import pytest
import yaml
from conftest import A2A_KEY, ROOT
from fakes import FakeRegistry, VersionFactory
from fastapi.testclient import TestClient

from skillops.a2a.envelope import DirectKey, generate_keypair
from skillops.a2a.factory import DeploymentApp
from skillops.a2a.smoke import SmokeError, SmokeRunner
from skillops.a2a.testing import CommandSpec, FakePlatform
from skillops.agent import AgentFactory
from skillops.config import AGENT_TAG, AgentConfig, EvalConfig
from skillops.evaluation import Evaluator, ScorerFactory
from skillops.evaluation.a2a_eval import A2AEvalAgent
from skillops.service import SkillService

AGENT_PY = '''
"""Agent test: BM-01 đạt nếu URD có chữ "Phạm vi", không thì không đạt."""
from skillops.agent import BaseAgent
from skillops.a2a.errors import input_invalid
from skillops.a2a.runtime import ReviewResult


class ScopeAgent(BaseAgent):
    """Kiểm mục phạm vi; tuỳ chọn `loi` -> lỗi đầu vào."""

    def predict(self, text):
        """Không dùng."""
        return {}

    def review(self, ctx):
        """Một kết luận."""
        if ctx.options.get("loi"):
            raise input_invalid("INPUT-001", "Thiếu URD")
        text = ctx.file("urd", required=True).read_text(encoding="utf-8")
        ok = "Phạm vi" in text
        first = text.split("\\n")[0]
        ev = [{"location": "dòng 1", "quote": first, "citationValid": True}]
        item = {"criterionCode": "BM-01", "verdict": "pass" if ok else "fail",
                "reason": "x", "evidence": ev}
        if not ok:
            item["fixSuggestion"] = "Thêm mục Phạm vi"
        return ReviewResult(items=[item])
'''


@pytest.fixture
def a2a_skill(tmp_path, skill_dir):
    """Skill có khai báo A2A và agent riêng."""
    target = tmp_path / "skill"
    shutil.copytree(skill_dir, target)
    (target / "a2a").mkdir()
    decl = ROOT / "tests" / "data" / "a2a" / "agent-card.yaml"
    shutil.copy(decl, target / "a2a" / "agent-card.yaml")
    (target / "scripts" / "scope_agent.py").write_text(AGENT_PY, encoding="utf-8")
    return target


@pytest.fixture
def samples(tmp_path):
    """Tệp URD mẫu và các lệnh mẫu (YAML)."""
    (tmp_path / "mau").mkdir()
    (tmp_path / "mau" / "dat.md").write_text("# 1. Phạm vi\nx\n", encoding="utf-8")
    (tmp_path / "mau" / "thieu.md").write_text("# 1. Khác\nx\n", encoding="utf-8")
    cmds = {
        "dat.yaml": {"inputs": {"urd": ["mau/dat.md"]}},
        "loi.yaml": {"inputs": {"urd": ["mau/dat.md"]}, "options": {"loi": True}},
        "loi-mong-loi.yaml": {
            "inputs": {"urd": ["mau/dat.md"]},
            "options": {"loi": True},
            "expect": "failed",
        },
    }
    for name, data in cmds.items():
        (tmp_path / name).write_text(yaml.safe_dump(data), encoding="utf-8")
    return tmp_path


# ---------- smoke ----------
@pytest.fixture
def deployment(serve_cfg, a2a_skill, tmp_path):
    """App agent của project (ghim v2) + client httpx đi thẳng vào app."""
    key = tmp_path / "agent.pem"
    key.write_bytes(generate_keypair()[0])
    tag = AgentConfig(cls="scripts/scope_agent.py:ScopeAgent").to_tag()
    registry = FakeRegistry(
        [VersionFactory.make(2, {AGENT_TAG: tag})], alias_version=2, pull_dir=a2a_skill
    )
    a2a = replace(serve_cfg.a2a, private_key_file=str(key))
    cfg = replace(serve_cfg, a2a=a2a)
    app = DeploymentApp(cfg, SkillService(cfg, registry=registry)).build()
    client = TestClient(app)

    def handler(request):
        """Chuyển request httpx vào app."""
        r = client.request(
            request.method,
            request.url.path,
            content=request.content,
            headers=dict(request.headers),
        )
        return httpx.Response(r.status_code, content=r.content, headers=r.headers)

    return a2a, httpx.Client(transport=httpx.MockTransport(handler))


def test_smoke_passes_and_expects_failures(deployment, samples):
    """Lệnh đạt; lệnh mong FAILED mà FAILED cũng đạt; mong COMPLETED mà FAILED: lỗi."""
    a2a, http = deployment
    runner = SmokeRunner(a2a, samples, http, timeout_s=10)
    assert runner.run("http://agent", ["dat.yaml", "loi-mong-loi.yaml"]) == 2
    with pytest.raises(SmokeError, match="INPUT-001"):
        runner.run("http://agent", ["loi.yaml"])


def test_smoke_with_wrong_key_fails(deployment, samples):
    """Khoá sai: SendMessage bị từ chối -> SmokeError."""
    a2a, http = deployment
    bad = replace(a2a, api_keys=("x" * 40,))
    with pytest.raises(SmokeError, match="HTTP 401"):
        SmokeRunner(bad, samples, http, timeout_s=10).run("http://agent", ["dat.yaml"])


def test_deployer_runs_smoke_commands(deployment, samples, project, monkeypatch):
    """RolloutChecks.smoke chạy smoke_commands của project vào bản mới."""
    from skillops.deploy.checks import RolloutChecks
    from skillops.deploy.state import RolloutError

    a2a, http = deployment
    seen = []

    class Deps:
        """Phụ thuộc tối thiểu của RolloutChecks."""

        def __init__(self):
            """Chỉ cần http."""
            self.http = http

    pkg = project.packaging("phan-loai-van-ban")
    smoke = replace(pkg.a2a, smoke_commands=("loi.yaml",))
    cfg = replace(
        project,
        root=samples,
        skills={"phan-loai-van-ban": replace(pkg, a2a=smoke)},
    )
    checks = RolloutChecks(cfg, Deps(), "phan-loai-van-ban", None)
    checks.serve = replace(
        checks.serve,
        a2a=replace(
            checks.serve.a2a,
            **{
                "private_key_file": a2a.private_key_file,
            },
        ),
    )
    monkeypatch.setattr(
        "skillops.a2a.smoke.SmokeRunner.run",
        lambda self, url, cmds: seen.append((url, tuple(cmds))) or len(cmds),
    )
    checks.smoke({"url": "http://agent"})
    assert seen == [("http://agent", ("loi.yaml",))]
    monkeypatch.undo()
    with pytest.raises(RolloutError, match="Smoke test không đạt"):
        checks.smoke({"url": "http://agent"})


# ---------- lệnh mẫu ----------
def test_command_spec_with_repo_and_direct_llm(tmp_path, monkeypatch):
    """Lệnh mẫu: kho mã thành archiveV2 tar.gz; directLlm đóng phong bì cho agent."""
    repo = tmp_path / "kho"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "a.py").write_text("x=1", encoding="utf-8")
    monkeypatch.setenv("SMOKE_KEY", "sk-ant-thu")
    spec = CommandSpec.from_dict(
        {
            "repositories": {"PH1": "kho"},
            "direct_llm": {"provider": "claude_cli", "api_key_env": "SMOKE_KEY"},
            "expect": "TASK_STATE_COMPLETED",
        },
        tmp_path,
    )
    assert spec.expect == "COMPLETED"
    key = DirectKey(generate_keypair()[0])
    platform = FakePlatform()
    try:
        cmd = platform.build(spec, ("a", "1.0.0"), key)
        ref = cmd["repositories"][0]["archiveV2"]
        data = httpx.get(ref["url"]).content
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tf:
            assert tf.getnames() == ["src/a.py"]
        direct = cmd["directLlm"]
        assert direct["providerType"] == "claude_cli"
        opened = key.open(
            direct["credential"], {"commandId": cmd["correlation"]["commandId"]}
        )
        assert opened["apiKey"] == "sk-ant-thu"
    finally:
        platform.close()
    with pytest.raises(ValueError, match="khoá lạ"):
        CommandSpec.from_dict({"lenh": 1}, tmp_path)


# ---------- eval.mode = a2a ----------
def test_eval_runs_cases_as_a2a_tasks(a2a_skill, samples, cfg):
    """Mỗi mẫu là một lượt A2A: verdict_accuracy, a2a_result_valid theo đáp án."""
    rows = [
        {"command": {"inputs": {"urd": ["mau/dat.md"]}}, "expected": {"BM-01": "pass"}},
        {
            "command": {"inputs": {"urd": ["mau/thieu.md"]}},
            "expected": {"BM-01": "pass"},
        },
        {"command": "loi.yaml", "expected": {"BM-01": "pass"}},
    ]
    gold = samples / "gold.jsonl"
    gold.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    ev = EvalConfig(
        dataset=gold,
        input_field="command",
        expected_field="expected",
        scorers=("verdict_accuracy", "a2a_result_valid"),
        mode="a2a",
    )
    agent_cfg = AgentConfig(cls="scripts/scope_agent.py:ScopeAgent")
    run_cfg = replace(cfg, eval=ev, agent=agent_cfg, root=samples)
    evaluator = Evaluator(run_cfg)
    agent = A2AEvalAgent(
        AgentFactory().build(a2a_skill, agent_cfg, samples), a2a_skill, samples
    )
    try:
        rows_out, metrics = evaluator.score_cases(
            agent, evaluator.load_cases(), a2a_skill
        )
    finally:
        agent.close()
    assert [r["verdict_accuracy"] for r in rows_out] == [1.0, 0.0, 0.0]
    assert [r["a2a_result_valid"] for r in rows_out] == [1.0, 1.0, 0.0]
    assert metrics["verdict_accuracy"] == pytest.approx(1 / 3)


def test_a2a_scorers_are_registered():
    """Hai scorer mới dựng được từ tên trong YAML."""
    names = [
        s.name
        for s in ScorerFactory().build_all(["verdict_accuracy", "a2a_result_valid"])
    ]
    assert names == ["verdict_accuracy", "a2a_result_valid"]


def test_eval_needs_declaration(skill_dir, cfg):
    """eval.mode=a2a mà skill chưa có a2a/agent-card.yaml: báo lỗi rõ."""
    agent = AgentFactory().build(skill_dir, cfg.agent, cfg.root)
    with pytest.raises(ValueError, match="a2a/agent-card.yaml"):
        A2AEvalAgent(agent, skill_dir, cfg.root)


def test_key_constant_is_long_enough():
    """Khoá test của conftest đủ 32 ký tự (hợp đồng 1.6.0)."""
    assert len(A2A_KEY) >= 32
