"""SkillService, app agent A2A của một deployment (skillops.a2a.factory) và CLI.

Registry giả trả về thư mục skill trên máy, không gọi MLflow. App A2A chạy thật qua
FakePlatform (URL ký sẵn, webhook): card, health, SendMessage -> result.
"""

import shutil
import time
from dataclasses import replace

import pytest
from conftest import A2A_KEY, CONFIG, PROJECT, SKILL
from fakes import FakeEvaluator, FakeRegistry, VersionFactory
from fastapi.testclient import TestClient

from skillops.a2a.envelope import generate_keypair
from skillops.a2a.factory import DeploymentApp, DeploymentAppFactory
from skillops.a2a.schema import ContractSchema
from skillops.a2a.testing import FakePlatform
from skillops.cli import SkillOpsCLI
from skillops.config import AGENT_TAG, AgentConfig, ConfigLoader
from skillops.deploy.runtime import DeployRuntime
from skillops.evaluation import Gate
from skillops.pipeline import SkillOps
from skillops.service import SkillService

# agent đã eval, ghi trên version (tag `agent`)
EVALUATED = {AGENT_TAG: AgentConfig(system_prompt="đã eval").to_tag()}
AGENT_PY = '''
"""Agent test: trả một kết luận cố định cho mọi lượt."""
from skillops.agent import BaseAgent
from skillops.a2a.runtime import ReviewResult


class FixedAgent(BaseAgent):
    """Đọc URD rồi kết luận BM-01 đạt."""

    def predict(self, text):
        """Không dùng."""
        return {}

    def review(self, ctx):
        """Một kết luận có dẫn chứng lấy từ tệp."""
        text = ctx.file("urd", required=True).read_text(encoding="utf-8")
        line = text.split("\\n")[0]
        ev = [{"location": "dòng 1", "quote": line, "citationValid": True}]
        item = {"criterionCode": "BM-01", "verdict": "pass", "reason": "có",
                "evidence": ev, "evidenceGrade": "A"}
        return ReviewResult(items=[item])
'''


@pytest.fixture
def registry(skill_dir):
    """Registry giả có version 3 đang mang @prod."""
    v3 = VersionFactory.make(3, {"skill_version": "3", **EVALUATED}, status="active")
    return FakeRegistry([v3], alias_version=3, pull_dir=skill_dir)


@pytest.fixture
def service(serve_cfg, registry):
    """SkillService của skill trong project van-thu, registry giả."""
    return SkillService(serve_cfg, registry=registry)


# ---------- SkillService ----------
def test_reload_without_prod_alias_fails(serve_cfg):
    """Chưa có version nào mang alias -> RuntimeError."""
    with pytest.raises(RuntimeError, match="Chưa có version nào"):
        SkillService(serve_cfg, registry=FakeRegistry()).reload()


def test_agent_comes_from_evaluated_version(service):
    """Deploy (agent=None): agent lấy từ tag `agent` của version đã eval."""
    loaded = service.reload()
    assert loaded.agent.config.system_prompt == "đã eval" and loaded.model == "offline"


def test_version_without_eval_cannot_be_served(serve_cfg, registry):
    """Version chưa eval chính thức (thiếu tag agent) -> RuntimeError rõ ràng."""
    registry.versions[3].tags.pop(AGENT_TAG)
    with pytest.raises(RuntimeError, match="chưa eval chính thức"):
        SkillService(serve_cfg, registry=registry).reload()


def test_dev_trial_uses_dev_agent(cfg, registry):
    """Dev thử (cfg.serving()): dùng agent trong skillops.yaml, không cần tag."""
    registry.versions[3].tags.pop(AGENT_TAG)
    loaded = SkillService(cfg.serving(), registry=registry).reload()
    assert loaded.agent.config == cfg.agent


def test_reload_and_info(service, registry, skill_dir):
    """reload pull bản @prod (giữ thư mục đã pull); info mô tả bản đang phục vụ."""
    loaded = service.reload()
    assert loaded.version == 3 and loaded.skill_version == "3"
    assert loaded.skill_dir == skill_dir
    assert registry.calls == [("pull", 3)]
    assert service.info()["version"] == 3 and service.info()["pinned"] is False


def test_runtime_from_env():
    """DeployRuntime đọc / ghi đúng biến môi trường."""
    rt = DeployRuntime(4, "v4-x", "redis://r:6379/0", "skillops:p:s:")
    env = rt.as_env()
    assert env == {
        "SKILLOPS_PIN_VERSION": "4",
        "SKILLOPS_DEPLOYMENT_ID": "v4-x",
        "SKILLOPS_STATE_URL": "redis://r:6379/0",
        "SKILLOPS_STATE_PREFIX": "skillops:p:s:",
    }
    assert DeployRuntime.from_env(env) == rt and rt.heartbeat
    assert DeployRuntime.from_env({}) == DeployRuntime()
    assert not DeployRuntime().pinned and not DeployRuntime().as_env()
    assert not DeployRuntime(4, "v4-x").heartbeat  # thiếu Redis: không heartbeat


def test_current_loads_lazily_once(service, registry):
    """current nạp lần đầu, các lần sau dùng lại."""
    first = service.current
    assert service.current is first
    assert registry.calls == [("pull", 3)]


# ---------- app agent A2A của deployment ----------
@pytest.fixture
def a2a_skill(tmp_path, skill_dir):
    """Bản build có khai báo A2A (a2a/agent-card.yaml) và agent riêng (scripts/)."""
    target = tmp_path / "skill"
    shutil.copytree(skill_dir, target)
    (target / "a2a").mkdir()
    shutil.copy(
        __import__("conftest").ROOT / "tests" / "data" / "a2a" / "agent-card.yaml",
        target / "a2a" / "agent-card.yaml",
    )
    (target / "scripts" / "fixed_agent.py").write_text(AGENT_PY, encoding="utf-8")
    return target


@pytest.fixture
def deployment(serve_cfg, a2a_skill, tmp_path, project, store):
    """Tiến trình agent do deploy dựng: ghim v2, khoá bí mật của agent, heartbeat."""
    key = tmp_path / "agent.pem"
    key.write_bytes(generate_keypair()[0])
    tag = AgentConfig(cls="scripts/fixed_agent.py:FixedAgent").to_tag()
    v2 = VersionFactory.make(2, {"skill_version": "2", AGENT_TAG: tag})
    registry = FakeRegistry([v2], alias_version=2, pull_dir=a2a_skill)
    runtime = DeployRuntime(2, "v2-abc", project.redis_url, store.prefix)
    cfg = replace(serve_cfg, a2a=replace(serve_cfg.a2a, private_key_file=str(key)))
    service = SkillService(cfg, registry=registry, runtime=runtime)
    return DeploymentApp(cfg, service)


def test_deployment_serves_card_and_health(deployment, store):
    """A1 card đúng hợp đồng + định danh project; A0 UP; heartbeat có số task."""
    with TestClient(deployment.build()) as c:
        card = c.get("/.well-known/agent-card.json").json()
        ContractSchema().check("AgentCard", card)
        params = card["capabilities"]["extensions"][0]["params"]
        assert (params["agentCode"], params["agentVersion"]) == (SKILL, "1.0.0")
        assert params["limits"]["maxActiveTasks"] == 2  # a2a.max_active_tasks
        assert card["supportedInterfaces"][0]["url"].startswith("http://gw.test:8000/")
        health = c.get("/health").json()
        assert health["status"] == "UP" and health["version"] == 2
        assert health["deployment_id"] == "v2-abc" and health["tasks"]["active"] == 0
        for _ in range(50):  # task nền gửi heartbeat ngay khi khởi động
            if store.traffic.tasks("v2-abc") is not None:
                break
            time.sleep(0.02)
        assert store.traffic.tasks("v2-abc") == {
            "active": 0,
            "completed": 0,
            "failed": 0,
            "canceled": 0,
        }


def test_deployment_runs_a_task(deployment, tmp_path):
    """SendMessage qua X-API-Key của project -> COMPLETED, result đúng hợp đồng."""
    platform = FakePlatform()
    urd = tmp_path / "urd.md"
    urd.write_text("# URD mẫu\n", encoding="utf-8")
    try:
        cmd = platform.command((SKILL, "1.0.0"), {"urd": [urd]})
        body = {
            "jsonrpc": "2.0",
            "id": "1",
            "method": "SendMessage",
            "params": platform.send_params(cmd),
        }
        with TestClient(deployment.build()) as c:
            bad = c.post("/a2a", json=body, headers={"X-API-Key": "sai" * 15})
            assert bad.status_code == 401
            r = c.post("/a2a", json=body, headers={"X-API-Key": A2A_KEY}).json()
            final = platform.wait_final(r["result"]["id"], 10)
        assert final["status"]["state"] == "TASK_STATE_COMPLETED"
        doc = platform.read_json(f"{cmd['correlation']['commandId']}/result")
        ContractSchema().check("ResultDocument", doc)
        item = doc["items"][0]
        assert item["evidence"][0]["quote"] == "# URD mẫu"
        assert item["promptVersion"] == f"{SKILL}@2"
    finally:
        platform.close()


def test_deploy_mode_needs_private_key(serve_cfg, a2a_skill):
    """Tiến trình của project (không phải dev) mà thiếu khoá bí mật: không khởi động."""
    tag = AgentConfig(cls="scripts/fixed_agent.py:FixedAgent").to_tag()
    v2 = VersionFactory.make(2, {AGENT_TAG: tag})
    registry = FakeRegistry([v2], alias_version=2, pull_dir=a2a_skill)
    cfg = replace(serve_cfg, a2a=replace(serve_cfg.a2a, private_key_file=None))
    with pytest.raises(RuntimeError, match="private_key_file"):
        DeploymentApp(cfg, SkillService(cfg, registry=registry))


def test_version_without_declaration_cannot_serve(serve_cfg, registry, tmp_path):
    """Bản build không có a2a/agent-card.yaml: không chạy được thành agent A2A."""
    key = tmp_path / "agent.pem"
    key.write_bytes(generate_keypair()[0])
    cfg = replace(serve_cfg, a2a=replace(serve_cfg.a2a, private_key_file=str(key)))
    with pytest.raises(RuntimeError, match="a2a/agent-card.yaml"):
        DeploymentApp(cfg, SkillService(cfg, registry=registry))


def test_from_env_project_or_dev(monkeypatch, serve_cfg, cfg):
    """uvicorn --factory: SKILLOPS_PROJECT + SKILLOPS_SKILL, hoặc SKILLOPS_CONFIG."""
    monkeypatch.setenv("SKILLOPS_PROJECT", str(PROJECT))
    monkeypatch.setenv("SKILLOPS_SKILL", SKILL)
    assert DeploymentAppFactory.from_env() == serve_cfg
    monkeypatch.delenv("SKILLOPS_SKILL")
    monkeypatch.setenv("SKILLOPS_CONFIG", str(CONFIG))
    assert DeploymentAppFactory.from_env() == cfg.serving()


# ---------- CLI ----------
@pytest.mark.parametrize(
    "argv, role",
    [
        (["--project", str(PROJECT), "serve", "--skill", SKILL], "project"),
        (["--config", str(CONFIG), "serve"], "skill"),
        (["--project", str(PROJECT), "status"], "project"),
        (["--config", str(CONFIG), "eval", "--version", "1"], "skill"),
    ],
)
def test_cli_loads_one_config_per_role(argv, role):
    """Lệnh của người deploy chỉ nạp project; của người viết skill chỉ nạp skill."""
    cli = SkillOpsCLI()
    project, cfg = cli.load_configs(cli.parser.parse_args(argv))
    assert (project is not None, cfg is not None) == (
        role == "project",
        role == "skill",
    )


def test_cli_bad_config_exits_2(tmp_path):
    """Config không tồn tại -> exit 2."""
    missing = str(tmp_path / "khong-co.yaml")
    with pytest.raises(SystemExit) as e:
        SkillOpsCLI.main(["--config", missing, "promote", "--version", "1"])
    assert e.value.code == 2


def cli_ops(registry, metrics):
    """SkillOps singleton dựng sẵn với cùng config mà CLI sẽ nạp."""
    cfg = ConfigLoader().load(CONFIG)
    gate = Gate.from_config(cfg.eval.gate, cfg.eval.compare_metric)
    return SkillOps(cfg, registry=registry, evaluator=FakeEvaluator(gate, metrics))


def test_cli_register_prints_version(skill_dir, capsys):
    """register in số version ra stdout (cho script / CI)."""
    cli_ops(FakeRegistry(), {})
    SkillOpsCLI.main(["--config", str(CONFIG), "register", "--skill", str(skill_dir)])
    assert capsys.readouterr().out.strip() == "1"


def test_cli_promote_rejected_exits_1():
    """promote không lên alias -> exit 1."""
    tags = {"accuracy": "0.5", "valid_json_rate": "1.0"}
    cli_ops(FakeRegistry([VersionFactory.make(1, tags)]), {})
    with pytest.raises(SystemExit) as e:
        SkillOpsCLI.main(["--config", str(CONFIG), "promote", "--version", "1"])
    assert e.value.code == 1
