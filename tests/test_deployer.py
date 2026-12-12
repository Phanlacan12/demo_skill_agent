"""Deployer: deploy skill vào project -> dựng API mới -> kiểm tra -> chuyển traffic.

Chạy trên Redis giả (fakeredis), launcher + HTTP giả (FakeCluster), đồng hồ giả.
"""

import json

import pytest
from conftest import CONFIG, PROJECT, SKILL
from fakes import FakeClock, FakeCluster, FakeRegistry, VersionFactory

from skillops.cli import SkillOpsCLI
from skillops.deploy.deployer import Deployer, RolloutError
from skillops.deploy.deps import DeployDeps
from skillops.deploy.project import ProjectLoader
from skillops.deploy.state import RolloutLocked

PROD = {"accuracy": "1.0", "valid_json_rate": "1.0"}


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


def test_first_deploy(deployer, cfg, store, cluster):
    """Lần đầu: dựng API cho @prod, thành stable, nhả khóa."""
    res = deployer.deploy(cfg)
    assert res.ok and res.version == 1
    assert stable_version(store) == 1
    assert statuses(store) == {res.deploy_id: "live"}
    assert cluster.running_versions() == [1]
    assert store.get_rollout()["phase"] == "done"
    assert store.lock_holder() is None


def test_bluegreen_switch_then_stop_old(deployer, cfg, store, registry, cluster):
    """Blue-green: chuyển 100% sang bản mới, drain rồi tắt bản cũ."""
    first = deployer.deploy(cfg)
    registry.alias_version = 2  # promote v2
    store.traffic.incr_inflight(first.deploy_id)  # một request đang chạy trên bản cũ
    res = deployer.deploy(cfg)
    assert res.ok and res.version == 2
    assert stable_version(store) == 2
    assert store.get_routing().previous_version == 1
    assert statuses(store) == {first.deploy_id: "stopped", res.deploy_id: "live"}
    assert cluster.running_versions() == [2]  # tắt bản cũ sau khi hết giờ drain


def test_same_version_is_noop(deployer, cfg, cluster):
    """Bản đang phục vụ đúng version: không làm gì."""
    first = deployer.deploy(cfg)
    again = deployer.deploy(cfg)
    assert again.ok and again.deploy_id == first.deploy_id
    prefix = "skillops:van-thu:phan-loai-van-ban:"
    starts = [c for c in cluster.calls if c[0] == "start"]
    assert starts == [("start", SKILL, 1, 8101, prefix)]


@pytest.mark.parametrize(
    "behavior, reason",
    [
        ("down", "không sẵn sàng"),
        ("crash", "đã thoát"),
        ("wrong_digest", "kỳ vọng version=2"),
        ("smoke_500", "Smoke test"),
    ],
)
def test_bad_new_version_keeps_old(deployer, cfg, store, behavior, reason):
    """Bản mới hỏng ở health / smoke: tắt bản mới, routing giữ nguyên."""
    cluster = deployer.deps.launcher
    first = deployer.deploy(cfg)
    deployer.deps.registry.alias_version = 2
    cluster.behavior[2] = behavior
    res = deployer.deploy(cfg)
    assert not res.ok and reason in res.message
    assert stable_version(store) == 1
    assert statuses(store) == {first.deploy_id: "live", res.deploy_id: "failed"}
    assert cluster.running_versions() == [1]
    assert store.get_rollout()["phase"] == "failed"
    assert store.lock_holder() is None


def test_canary_goes_through_all_steps(deployer, cfg, store, cluster, clock):
    """Canary: qua 10% và 50% rồi thành stable."""
    registry = deployer.deps.registry
    deployer.deploy(cfg)
    registry.alias_version = 2
    weights = []
    clock.on_sleep = lambda: weights.append(store.get_routing().canary_weight)
    res = deployer.deploy(cfg, strategy="canary")
    assert res.ok
    assert {10, 50} <= set(weights)
    r = store.get_routing()
    assert r.stable.version == 2 and r.canary is None and r.canary_weight == 0
    assert cluster.running_versions() == [2]


def test_canary_rolls_back_on_errors(deployer, cfg, store, cluster, clock):
    """Tỉ lệ lỗi của canary vượt ngưỡng: rút về bản cũ, tắt bản mới."""
    registry = deployer.deps.registry
    deployer.deploy(cfg)
    registry.alias_version = 2

    def traffic():
        """Mỗi nhịp chờ: 2 request qua canary, 1 lỗi -> 50% lỗi."""
        canary = store.get_routing().canary
        if canary:
            store.traffic.record_result(canary.deploy_id, True)
            store.traffic.record_result(canary.deploy_id, False)

    clock.on_sleep = traffic
    res = deployer.deploy(cfg, strategy="canary")
    assert not res.ok and "tỉ lệ lỗi" in res.message
    r = store.get_routing()
    assert r.stable.version == 1 and r.canary is None and r.canary_weight == 0
    assert cluster.running_versions() == [1]


def test_canary_without_healthy_old_goes_bluegreen(deployer, cfg, store):
    """Lần đầu (không có bản cũ để chia traffic): canary chuyển thẳng 100%."""
    res = deployer.deploy(cfg, strategy="canary")
    assert res.ok and store.get_routing().canary_weight == 0


def test_unexpected_error_aborts_and_raises(deployer, cfg, store, cluster, monkeypatch):
    """Lỗi không lường trước: vẫn tắt bản mới, đánh dấu failed rồi ném tiếp."""

    def boom(*_args):
        """Launcher hỏng."""
        raise OSError("không bật được")

    monkeypatch.setattr(cluster, "start", boom)
    with pytest.raises(OSError):
        deployer.deploy(cfg)
    assert list(statuses(store).values()) == ["failed"]
    assert store.get_routing().stable is None and store.lock_holder() is None


def test_locked_rollout_refused(deployer, cfg, store):
    """Đang có lần triển khai khác: từ chối."""
    with store.rollout_lock(60):
        with pytest.raises(RolloutLocked):
            deployer.deploy(cfg)


def test_explicit_version_and_rollback(deployer, cfg, store, registry, cluster):
    """deploy --version và rollback về version phục vụ trước đó."""
    deployer.deploy(cfg)
    registry.alias_version = 3
    deployer.deploy(cfg)
    assert stable_version(store) == 3
    res = deployer.rollback(cfg)
    assert res.ok and stable_version(store) == 1
    assert cluster.running_versions() == [1]
    res = deployer.deploy(cfg, version=2)
    assert res.ok and stable_version(store) == 2


def test_rollback_without_history(deployer, cfg):
    """Chưa có version nào trước đó: không rollback được."""
    with pytest.raises(RolloutError, match="Chưa có version"):
        deployer.rollback(cfg)


def test_no_prod_alias(deployer, cfg, registry):
    """Chưa promote version nào: không deploy được."""
    registry.alias_version = None
    with pytest.raises(RolloutError, match="Chưa có version nào mang"):
        deployer.deploy(cfg)


def test_invalid_strategy(deployer, cfg):
    """Chiến lược lạ -> ValueError."""
    with pytest.raises(ValueError, match="strategy"):
        deployer.deploy(cfg, strategy="rolling")


def test_first_deploy_registers_skill(deployer, cfg, project_store):
    """Deploy thành công thì skill vào project: gateway nhận /<tên skill>/..."""
    assert not project_store.skills()
    deployer.deploy(cfg)
    assert project_store.skills()[SKILL]["config"] == str(CONFIG)


def test_failed_first_deploy_not_registered(deployer, cfg, project_store, cluster):
    """Lần đầu mà bản mới hỏng: skill không vào project."""
    cluster.behavior[1] = "down"
    assert not deployer.deploy(cfg).ok
    assert not project_store.skills()


def test_status(deployer, cfg, store, registry, cluster):
    """status: routing, API đang chạy, cảnh báo khi API chết / lệch alias."""
    assert deployer.status()["skills"] == {}  # project chưa có skill nào
    one = deployer.status(cfg)["skills"][SKILL]
    assert "Chưa có bản nào nhận traffic" in one["warnings"][0]
    first = deployer.deploy(cfg)
    store.traffic.heartbeat(first.deploy_id)
    st = deployer.status()  # cả project: đọc config đã đăng ký của skill
    assert st["project"] == "van-thu" and st["warnings"] == []
    sk = st["skills"][SKILL]
    assert (
        sk["route"] == f"/{SKILL}" and sk["skill"] == "skills:/phan-loai-van-ban@prod"
    )
    assert sk["prod_version"] == 1 and sk["routing"]["stable"]["version"] == 1
    [d] = sk["deployments"]
    assert d["status"] == "live" and d["health"]["ok"]
    assert d["process_running"] and d["last_heartbeat"]

    registry.alias_version = 2  # promote nhưng chưa deploy
    cluster.procs[int(d["pid"])]["running"] = False  # API chết
    warnings = deployer.status()["warnings"]
    assert any(w.startswith(f"{SKILL}: ") for w in warnings)
    assert any("không trả lời /health" in w for w in warnings)
    assert any("@prod là v2 nhưng đang phục vụ v1" in w for w in warnings)


def test_status_with_unreadable_config(deployer, cfg, project_store):
    """Config đã đăng ký không đọc được: vẫn có trạng thái, kèm cảnh báo."""
    deployer.deploy(cfg)
    project_store.r.hset(
        project_store.key("skills"), SKILL, '{"config": "/khong/co.yaml"}'
    )
    sk = deployer.status()["skills"][SKILL]
    assert sk["prod_version"] is None and sk["routing"]["stable"]["version"] == 1
    assert any("Không đọc được skillops.yaml" in w for w in sk["warnings"])


def test_undeploy(deployer, cfg, store, project_store, cluster):
    """undeploy: tắt mọi API, xóa routing, gỡ skill khỏi project."""
    deployer.deploy(cfg)
    stopped = deployer.undeploy()
    assert list(stopped) == [SKILL] and len(stopped[SKILL]) == 1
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
    """deploy cần --config + --project; status / undeploy chỉ cần --project."""
    project = ["--project", str(PROJECT)]
    code, out = run_cli(capsys, "--config", str(CONFIG), *project, "deploy")
    assert code == 0 and out["ok"]
    assert (out["project"], out["skill"], out["version"]) == ("van-thu", SKILL, 1)
    code, out = run_cli(capsys, *project, "status")
    assert code == 0 and list(out["skills"]) == [SKILL]
    code, out = run_cli(capsys, *project, "undeploy")
    assert code == 0 and list(out["stopped"]) == [SKILL]
    code, out = run_cli(capsys, *project, "status")
    assert out["skills"] == {}


@pytest.mark.usefixtures("cli_deps")
def test_cli_deploy_needs_skill_config(capsys, tmp_path):
    """deploy không có config của skill -> exit 2."""
    missing = str(tmp_path / "khong-co.yaml")
    code, _ = run_cli(capsys, "--config", missing, "--project", str(PROJECT), "deploy")
    assert code == 2


@pytest.mark.usefixtures("cli_deps")
def test_cli_rollback_refused_exits_1(capsys):
    """rollback khi chưa có version trước đó -> JSON ok=false, exit 1."""
    args = ["--config", str(CONFIG), "--project", str(PROJECT), "rollback"]
    code, out = run_cli(capsys, *args)
    assert code == 1 and out["ok"] is False
