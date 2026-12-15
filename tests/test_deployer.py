"""Deployer: deploy bản build mới của agent -> kiểm tra -> chuyển task mới -> drain.

Chạy trên Redis giả (fakeredis), launcher + HTTP giả (FakeCluster), đồng hồ giả.
"""

import json

import pytest
from conftest import GROUP, PROJECT, SKILL
from fakes import FakeClock, FakeCluster, FakeRegistry, VersionFactory

from skillops.a2a.card import DIGEST_TAG
from skillops.cli import SkillOpsCLI
from skillops.config import AGENT_TAG, AgentConfig
from skillops.deploy.deployer import Deployer, RolloutError
from skillops.deploy.deps import DeployDeps
from skillops.deploy.project import ProjectLoader
from skillops.deploy.state import RolloutLocked

# version đã eval chính thức: có metric, agent đã eval (tag `agent`), khai báo A2A
PROD = {
    "accuracy": "1.0",
    "valid_json_rate": "1.0",
    AGENT_TAG: AgentConfig().to_tag(),
    DIGEST_TAG: "d" * 64,
}


@pytest.fixture
def project():
    """Project ví dụ với thời gian chờ ngắn và ngưỡng canary dễ kiểm."""
    overrides = {
        "rollout": {
            "health_timeout_s": 5,
            "canary": {
                "steps": [10, 50, 100],
                "step_interval_s": 3,
                "min_requests": 5,
                "max_error_rate": 0.2,
            },
            "drain_timeout_s": 2,
        }
    }
    return ProjectLoader().load(PROJECT, overrides=overrides, env_file=False)


@pytest.fixture
def cluster():
    """Các tiến trình API giả."""
    return FakeCluster()


@pytest.fixture
def clock():
    """Đồng hồ giả."""
    return FakeClock()


@pytest.fixture
def registry():
    """v1..v3 đã chấm, @prod trỏ v1."""
    versions = [VersionFactory.make(v, PROD, status="active") for v in (1, 2, 3)]
    return FakeRegistry(versions, alias_version=1)


@pytest.fixture
def deployer(project, project_store, registry, cluster, clock):
    """Deployer của project dùng toàn phụ thuộc giả."""
    deps = DeployDeps(
        state=project_store,
        registry=registry,
        launcher=cluster,
        http=cluster.client(),
        sleep=clock.sleep,
        clock=clock,
    )
    return Deployer(project, deps)


def stable_version(store):
    """Version của bản stable (None nếu chưa có)."""
    r = store.get_routing()
    return r.stable.version if r.stable else None


def statuses(store):
    """deploy_id -> status."""
    return {d["id"]: d["status"] for d in store.list_deploys()}


def test_first_deploy(deployer, store, cluster):
    """Lần đầu: dựng API cho @prod, thành stable, nhả khóa."""
    res = deployer.deploy(SKILL)
    assert res.ok and res.version == 1
    assert stable_version(store) == 1
    assert statuses(store) == {res.deploy_id: "live"}
    assert cluster.running_versions() == [1]
    assert store.get_rollout()["phase"] == "done"
    assert store.lock_holder() is None


def test_bluegreen_switch_then_stop_old(deployer, store, registry, cluster):
    """Blue-green: task mới sang bản mới; bản cũ hết task thì tắt ngay."""
    first = deployer.deploy(SKILL)
    registry.alias_version = 2  # promote v2
    store.traffic.heartbeat(first.deploy_id, {"active": 0})
    res = deployer.deploy(SKILL)
    assert res.ok and res.version == 2
    assert stable_version(store) == 2
    assert store.get_routing().previous_version == 1
    assert statuses(store) == {first.deploy_id: "stopped", res.deploy_id: "live"}
    assert cluster.running_versions() == [2]


def test_old_build_keeps_running_tasks(deployer, store, registry, cluster):
    """Bản cũ còn task (heartbeat): để DRAINING, không giết task; hết task thì reap."""
    first = deployer.deploy(SKILL)
    registry.alias_version = 2
    store.traffic.heartbeat(first.deploy_id, {"active": 1})
    res = deployer.deploy(SKILL)
    assert res.ok and stable_version(store) == 2
    assert statuses(store) == {first.deploy_id: "draining", res.deploy_id: "live"}
    assert cluster.running_versions() == [1, 2]  # task trên bản cũ vẫn chạy tiếp
    store.traffic.heartbeat(first.deploy_id, {"active": 0})
    deployer.status(SKILL)  # status (và deploy) dọn bản DRAINING đã hết task
    assert statuses(store)[first.deploy_id] == "stopped"
    assert cluster.running_versions() == [2]


def test_same_version_is_noop(deployer, cluster):
    """Bản đang phục vụ đúng version: không làm gì."""
    first = deployer.deploy(SKILL)
    again = deployer.deploy(SKILL)
    assert again.ok and again.deploy_id == first.deploy_id
    prefix = f"skillops:van-thu:{GROUP}:"
    starts = [c for c in cluster.calls if c[0] == "start"]
    assert starts == [("start", SKILL, 1, 8101, prefix)]


@pytest.mark.parametrize(
    "behavior, reason",
    [
        ("down", "không sẵn sàng"),
        ("crash", "đã thoát"),
        ("wrong_digest", "kỳ vọng version=2"),
        ("card_500", "Card"),
    ],
)
def test_bad_new_version_keeps_old(deployer, store, behavior, reason):
    """Bản mới hỏng ở health / card: tắt bản mới, routing giữ nguyên."""
    cluster = deployer.deps.launcher
    first = deployer.deploy(SKILL)
    deployer.deps.registry.alias_version = 2
    cluster.behavior[2] = behavior
    res = deployer.deploy(SKILL)
    assert not res.ok and reason in res.message
    assert stable_version(store) == 1
    assert statuses(store) == {first.deploy_id: "live", res.deploy_id: "failed"}
    assert cluster.running_versions() == [1]
    assert store.get_rollout()["phase"] == "failed"
    assert store.lock_holder() is None


def test_canary_goes_through_all_steps(deployer, store, cluster, clock):
    """Canary: qua 10% và 50% rồi thành stable."""
    registry = deployer.deps.registry
    deployer.deploy(SKILL)
    registry.alias_version = 2
    weights = []
    clock.on_sleep = lambda: weights.append(store.get_routing().canary_weight)
    res = deployer.deploy(SKILL, strategy="canary")
    assert res.ok
    assert {10, 50} <= set(weights)
    r = store.get_routing()
    assert r.stable.version == 2 and r.canary is None and r.canary_weight == 0
    assert cluster.running_versions() == [2]


def test_canary_rolls_back_on_errors(deployer, store, cluster, clock):
    """Tỉ lệ lỗi của canary vượt ngưỡng: rút về bản cũ, tắt bản mới."""
    registry = deployer.deps.registry
    deployer.deploy(SKILL)
    registry.alias_version = 2

    def traffic():
        """Mỗi nhịp chờ: 2 request qua canary, 1 lỗi -> 50% lỗi."""
        canary = store.get_routing().canary
        if canary:
            store.traffic.record_result(canary.deploy_id, True)
            store.traffic.record_result(canary.deploy_id, False)

    clock.on_sleep = traffic
    res = deployer.deploy(SKILL, strategy="canary")
    assert not res.ok and "tỉ lệ lỗi" in res.message
    r = store.get_routing()
    assert r.stable.version == 1 and r.canary is None and r.canary_weight == 0
    assert cluster.running_versions() == [1]


def test_canary_without_healthy_old_goes_bluegreen(deployer, store):
    """Lần đầu (không có bản cũ để chia traffic): canary chuyển thẳng 100%."""
    res = deployer.deploy(SKILL, strategy="canary")
    assert res.ok and store.get_routing().canary_weight == 0


def test_unexpected_error_aborts_and_raises(deployer, store, cluster, monkeypatch):
    """Lỗi không lường trước: vẫn tắt bản mới, đánh dấu failed rồi ném tiếp."""

    def boom(*_args):
        """Launcher hỏng."""
        raise OSError("không bật được")

    monkeypatch.setattr(cluster, "start", boom)
    with pytest.raises(OSError):
        deployer.deploy(SKILL)
    assert list(statuses(store).values()) == ["failed"]
    assert store.get_routing().stable is None and store.lock_holder() is None


def test_locked_rollout_refused(deployer, store):
    """Đang có lần triển khai khác: từ chối."""
    with store.rollout_lock(60):
        with pytest.raises(RolloutLocked):
            deployer.deploy(SKILL)


def test_explicit_version_and_rollback(deployer, store, registry, cluster):
    """deploy --version và rollback về version phục vụ trước đó."""
    deployer.deploy(SKILL)
    registry.alias_version = 3
    deployer.deploy(SKILL)
    assert stable_version(store) == 3
    res = deployer.rollback(SKILL)
    assert res.ok and stable_version(store) == 1
    assert cluster.running_versions() == [1]
    res = deployer.deploy(SKILL, version=2)
    assert res.ok and stable_version(store) == 2


def test_rollback_without_history(deployer):
    """Chưa có version nào trước đó: không rollback được."""
    with pytest.raises(RolloutError, match="Chưa có version"):
        deployer.rollback(SKILL)


def test_no_prod_alias(deployer, registry):
    """Chưa promote version nào: không deploy được."""
    registry.alias_version = None
    with pytest.raises(RolloutError, match="Chưa có version nào mang"):
        deployer.deploy(SKILL)


def test_invalid_strategy(deployer):
    """Chiến lược lạ -> ValueError."""
    with pytest.raises(ValueError, match="strategy"):
        deployer.deploy(SKILL, strategy="rolling")


def test_first_deploy_registers_skill(deployer, project_store):
    """Deploy thành công: nhóm vào project, card của nhóm ghi vào Redis (gateway)."""
    assert not project_store.skills()
    deployer.deploy(SKILL)
    info = project_store.skills()[GROUP]
    assert info["uri"] == "skills:/phan-loai-van-ban@prod" and "config" not in info
    card = project_store.skill(GROUP).front.get_card()
    params = card["capabilities"]["extensions"][0]["params"]
    assert (params["agentCode"], params["agentVersion"]) == (SKILL, "1.0.0")


def test_declaration_change_needs_new_agent_version(deployer, store, registry, cluster):
    """Bản build mới có phần khai báo khác nhóm đang chạy: từ chối, bản cũ giữ."""
    deployer.deploy(SKILL)
    registry.alias_version = 2
    cluster.behavior[2] = "other_card"
    res = deployer.deploy(SKILL)
    assert (
        not res.ok and "tăng skills.phan-loai-van-ban.a2a.agent_version" in res.message
    )
    assert stable_version(store) == 1


def test_version_without_declaration_is_refused(deployer, registry, cluster):
    """Version không có a2a/agent-card.yaml (thiếu tag): không dựng tiến trình nào."""
    registry.versions[4] = VersionFactory.make(
        4, {k: v for k, v in PROD.items() if k != DIGEST_TAG}
    )
    with pytest.raises(RolloutError, match="a2a/agent-card.yaml"):
        deployer.deploy(SKILL, version=4)
    assert not [c for c in cluster.calls if c[0] == "start"]


def test_failed_first_deploy_not_registered(deployer, project_store, cluster):
    """Lần đầu mà bản mới hỏng: skill không vào project."""
    cluster.behavior[1] = "down"
    assert not deployer.deploy(SKILL).ok
    assert not project_store.skills()


def test_status(deployer, store, registry, cluster):
    """status: routing, API đang chạy, cảnh báo khi API chết / lệch alias."""
    assert deployer.status()["skills"] == {}  # project chưa có skill nào
    one = deployer.status(SKILL)["skills"][GROUP]
    assert "Chưa có bản nào nhận traffic" in one["warnings"][0]
    first = deployer.deploy(SKILL)
    store.traffic.heartbeat(first.deploy_id)
    st = deployer.status()  # cả project: chỉ cần file project
    assert st["project"] == "van-thu" and st["warnings"] == []
    sk = st["skills"][GROUP]
    assert sk["agent_url"] == f"http://gw.test:8000/{SKILL}/1.0.0"
    assert sk["skill"] == "skills:/phan-loai-van-ban@prod" and sk["agent"] == GROUP
    assert sk["prod_version"] == 1 and sk["routing"]["stable"]["version"] == 1
    [d] = sk["deployments"]
    assert d["status"] == "live" and d["health"]["ok"]
    assert d["process_running"] and d["last_heartbeat"]

    registry.alias_version = 2  # promote nhưng chưa deploy
    cluster.procs[int(d["pid"])]["running"] = False  # API chết
    warnings = deployer.status()["warnings"]
    assert any(w.startswith(f"{GROUP}: ") for w in warnings)
    assert any("không trả lời /health" in w for w in warnings)
    assert any("@prod là v2 nhưng đang phục vụ v1" in w for w in warnings)


def test_status_when_mlflow_down(deployer, registry):
    """MLflow không trả lời: vẫn có trạng thái service, chỉ thiếu prod_version."""
    deployer.deploy(SKILL)

    def down(*_args, **_kwargs):
        """MLflow lỗi kết nối."""
        raise OSError("connection refused")

    registry.resolve = down
    sk = deployer.status()["skills"][GROUP]
    assert sk["prod_version"] is None and sk["routing"]["stable"]["version"] == 1


def test_deploy_needs_official_eval(deployer, registry, cluster):
    """Version chưa eval chính thức (thiếu tag agent) -> không dựng API nào."""
    registry.versions[4] = VersionFactory.make(4, {"accuracy": "1.0"})
    with pytest.raises(RolloutError, match="chưa eval chính thức"):
        deployer.deploy(SKILL, version=4)
    assert not [c for c in cluster.calls if c[0] == "start"]


def test_undeploy(deployer, store, project_store, cluster):
    """undeploy: tắt mọi API, xóa routing, gỡ skill khỏi project."""
    deployer.deploy(SKILL)
    stopped = deployer.undeploy()
    assert list(stopped) == [GROUP] and len(stopped[GROUP]) == 1
    assert store.get_routing().stable is None
    assert cluster.running_versions() == [] and not project_store.skills()


@pytest.fixture
def cli_deps(project_store, registry, cluster, clock):
    """Deployer dựng sẵn với đúng project mà CLI sẽ nạp, phụ thuộc giả."""
    deps = DeployDeps(
        state=project_store,
        registry=registry,
        launcher=cluster,
        http=cluster.client(),
        sleep=clock.sleep,
        clock=clock,
    )
    return Deployer(ProjectLoader().load(PROJECT), deps)


def run_cli(capsys, *args):
    """Chạy `skillops ...`, trả (mã thoát, JSON in ra stdout)."""
    code = 0
    try:
        SkillOpsCLI.main(list(args))
    except SystemExit as e:
        code = int(e.code or 0)
    out = capsys.readouterr().out
    return code, json.loads(out) if out.strip() else None


@pytest.mark.usefixtures("cli_deps")
def test_cli_deploy_status_undeploy(capsys):
    """Lệnh của người deploy chỉ cần --project (+ --skill), không cần --config."""
    project = ["--project", str(PROJECT)]
    code, out = run_cli(capsys, *project, "deploy", "--skill", SKILL)
    assert code == 0 and out["ok"]
    assert (out["project"], out["skill"], out["version"]) == ("van-thu", SKILL, 1)
    code, out = run_cli(capsys, *project, "status")
    assert code == 0 and list(out["skills"]) == [GROUP]
    code, out = run_cli(capsys, *project, "status", "--skill", SKILL)
    assert code == 0 and out["skills"][GROUP]["prod_version"] == 1
    code, out = run_cli(capsys, *project, "undeploy")
    assert code == 0 and list(out["stopped"]) == [GROUP]
    code, out = run_cli(capsys, *project, "status")
    assert out["skills"] == {}


@pytest.mark.usefixtures("cli_deps")
def test_cli_deploy_ignores_skill_config(capsys, tmp_path):
    """--config sai không ảnh hưởng lệnh của người deploy (không đọc tới)."""
    missing = str(tmp_path / "khong-co.yaml")
    args = ["--config", missing, "--project", str(PROJECT)]
    code, out = run_cli(capsys, *args, "deploy", "--skill", SKILL)
    assert code == 0 and out["ok"]


def test_cli_deploy_needs_skill_name(capsys):
    """deploy thiếu --skill -> argparse báo lỗi (exit 2)."""
    code, _ = run_cli(capsys, "--project", str(PROJECT), "deploy")
    assert code == 2


@pytest.mark.usefixtures("cli_deps")
def test_cli_rollback_refused_exits_1(capsys):
    """rollback khi chưa có version trước đó -> JSON ok=false, exit 1."""
    args = ["--project", str(PROJECT), "rollback", "--skill", SKILL]
    code, out = run_cli(capsys, *args)
    assert code == 1 and out["ok"] is False
