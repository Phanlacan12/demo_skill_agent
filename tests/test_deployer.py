"""Deployer: dựng API mới -> kiểm tra -> chuyển traffic -> tắt API cũ.

Chạy trên Redis giả (fakeredis), launcher + HTTP giả (FakeCluster), đồng hồ giả.
"""

import pytest
from conftest import CONFIG
from fakes import FakeClock, FakeCluster, FakeRegistry, VersionFactory

from skillops.config import ConfigLoader
from skillops.deploy.deployer import Deployer, RolloutError
from skillops.deploy.deps import DeployDeps
from skillops.deploy.state import RolloutLocked

PROD = {"accuracy": "1.0", "valid_json_rate": "1.0"}


@pytest.fixture
def cfg():
    """Config ví dụ với thời gian chờ ngắn và ngưỡng canary dễ kiểm."""
    overrides = {
        "deploy": {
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
    return ConfigLoader().load(CONFIG, overrides=overrides, env_file=False)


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
def deployer(cfg, store, registry, cluster, clock):
    """Deployer dùng toàn phụ thuộc giả."""
    deps = DeployDeps(
        state=store,
        registry=registry,
        launcher=cluster,
        http=cluster.client(),
        sleep=clock.sleep,
        clock=clock,
    )
    return Deployer(cfg, deps)


def stable_version(store):
    """Version của bản stable (None nếu chưa có)."""
    r = store.get_routing()
    return r.stable.version if r.stable else None


def statuses(store):
    """deploy_id -> status."""
    return {d["id"]: d["status"] for d in store.list_deploys()}


def test_first_deploy(deployer, store, cluster):
    """Lần đầu: dựng API cho @prod, thành stable, nhả khóa."""
    res = deployer.deploy()
    assert res.ok and res.version == 1
    assert stable_version(store) == 1
    assert statuses(store) == {res.deploy_id: "live"}
    assert cluster.running_versions() == [1]
    assert store.get_rollout()["phase"] == "done"
    assert store.lock_holder() is None


def test_bluegreen_switch_then_stop_old(deployer, store, registry, cluster):
    """Blue-green: chuyển 100% sang bản mới, drain rồi tắt bản cũ."""
    first = deployer.deploy()
    registry.alias_version = 2  # promote v2
    store.traffic.incr_inflight(first.deploy_id)  # một request đang chạy trên bản cũ
    res = deployer.deploy()
    assert res.ok and res.version == 2
    assert stable_version(store) == 2
    assert store.get_routing().previous_version == 1
    assert statuses(store) == {first.deploy_id: "stopped", res.deploy_id: "live"}
    assert cluster.running_versions() == [2]  # tắt bản cũ sau khi hết giờ drain


def test_same_version_is_noop(deployer, cluster):
    """Bản đang phục vụ đúng version: không làm gì."""
    first = deployer.deploy()
    again = deployer.deploy()
    assert again.ok and again.deploy_id == first.deploy_id
    assert [c for c in cluster.calls if c[0] == "start"] == [("start", 1, 8101)]


@pytest.mark.parametrize(
    "behavior, reason",
    [
        ("down", "không sẵn sàng"),
        ("crash", "đã thoát"),
        ("wrong_digest", "kỳ vọng version=2"),
        ("smoke_500", "Smoke test"),
    ],
)
def test_bad_new_version_keeps_old(deployer, store, cluster, behavior, reason):
    """Bản mới hỏng ở health / smoke: tắt bản mới, routing giữ nguyên."""
    first = deployer.deploy()
    deployer.deps.registry.alias_version = 2
    cluster.behavior[2] = behavior
    res = deployer.deploy()
    assert not res.ok and reason in res.message
    assert stable_version(store) == 1
    assert statuses(store) == {first.deploy_id: "live", res.deploy_id: "failed"}
    assert cluster.running_versions() == [1]
    assert store.get_rollout()["phase"] == "failed"
    assert store.lock_holder() is None


def test_canary_goes_through_all_steps(deployer, store, registry, cluster, clock):
    """Canary: qua 10% và 50% rồi thành stable."""
    deployer.deploy()
    registry.alias_version = 2
    weights = []
    clock.on_sleep = lambda: weights.append(store.get_routing().canary_weight)
    res = deployer.deploy(strategy="canary")
    assert res.ok
    assert {10, 50} <= set(weights)
    r = store.get_routing()
    assert r.stable.version == 2 and r.canary is None and r.canary_weight == 0
    assert cluster.running_versions() == [2]


def test_canary_rolls_back_on_errors(deployer, store, registry, cluster, clock):
    """Tỉ lệ lỗi của canary vượt ngưỡng: rút về bản cũ, tắt bản mới."""
    deployer.deploy()
    registry.alias_version = 2

    def traffic():
        """Mỗi nhịp chờ: 2 request qua canary, 1 lỗi -> 50% lỗi."""
        canary = store.get_routing().canary
        if canary:
            store.traffic.record_result(canary.deploy_id, True)
            store.traffic.record_result(canary.deploy_id, False)

    clock.on_sleep = traffic
    res = deployer.deploy(strategy="canary")
    assert not res.ok and "tỉ lệ lỗi" in res.message
    r = store.get_routing()
    assert r.stable.version == 1 and r.canary is None and r.canary_weight == 0
    assert cluster.running_versions() == [1]


def test_canary_without_healthy_old_goes_bluegreen(deployer, store):
    """Lần đầu (không có bản cũ để chia traffic): canary chuyển thẳng 100%."""
    res = deployer.deploy(strategy="canary")
    assert res.ok and store.get_routing().canary_weight == 0


def test_unexpected_error_aborts_and_raises(deployer, store, cluster, monkeypatch):
    """Lỗi không lường trước: vẫn tắt bản mới, đánh dấu failed rồi ném tiếp."""

    def boom(*_args):
        """Launcher hỏng."""
        raise OSError("không bật được")

    monkeypatch.setattr(cluster, "start", boom)
    with pytest.raises(OSError):
        deployer.deploy()
    assert list(statuses(store).values()) == ["failed"]
    assert store.get_routing().stable is None and store.lock_holder() is None


def test_locked_rollout_refused(deployer, store):
    """Đang có lần triển khai khác: từ chối."""
    with store.rollout_lock(60):
        with pytest.raises(RolloutLocked):
            deployer.deploy()


def test_explicit_version_and_rollback(deployer, store, registry, cluster):
    """deploy --version và rollback về version phục vụ trước đó."""
    deployer.deploy()
    registry.alias_version = 3
    deployer.deploy()
    assert stable_version(store) == 3
    res = deployer.rollback()
    assert res.ok and stable_version(store) == 1
    assert cluster.running_versions() == [1]
    res = deployer.deploy(version=2)
    assert res.ok and stable_version(store) == 2


def test_rollback_without_history(deployer):
    """Chưa có version nào trước đó: không rollback được."""
    with pytest.raises(RolloutError, match="Chưa có version"):
        deployer.rollback()


def test_no_prod_alias(deployer, registry):
    """Chưa promote version nào: không deploy được."""
    registry.alias_version = None
    with pytest.raises(RolloutError, match="Chưa có version nào mang"):
        deployer.deploy()


def test_invalid_strategy(deployer):
    """Chiến lược lạ -> ValueError."""
    with pytest.raises(ValueError, match="strategy"):
        deployer.deploy(strategy="rolling")


def test_status(deployer, store, registry, cluster):
    """status: routing, API đang chạy, cảnh báo khi API chết / lệch alias."""
    assert "Chưa có bản nào nhận traffic" in deployer.status()["warnings"][0]
    first = deployer.deploy()
    store.traffic.heartbeat(first.deploy_id)
    st = deployer.status()
    assert st["warnings"] == []
    assert st["prod_version"] == 1 and st["routing"]["stable"]["version"] == 1
    [d] = st["deployments"]
    assert d["status"] == "live" and d["health"]["ok"]
    assert d["process_running"] and d["last_heartbeat"]

    registry.alias_version = 2  # promote nhưng chưa deploy
    cluster.procs[int(d["pid"])]["running"] = False  # API chết
    warnings = deployer.status()["warnings"]
    assert any("không trả lời /health" in w for w in warnings)
    assert any("@prod là v2 nhưng đang phục vụ v1" in w for w in warnings)


def test_undeploy_all(deployer, store, cluster):
    """undeploy: tắt mọi API, xóa routing."""
    deployer.deploy()
    stopped = deployer.undeploy_all()
    assert len(stopped) == 1
    assert store.get_routing().stable is None
    assert cluster.running_versions() == []
