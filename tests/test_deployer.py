"""Deployer: dựng API mới → kiểm tra → chuyển traffic → tắt API cũ, trên Redis/launcher/HTTP/đồng hồ giả."""

import pytest
from fakes import FakeClock, FakeCluster, FakeRegistry, make_version

from skillops.config import Settings
from skillops.deployer import Deployer, RolloutError
from skillops.state import RolloutLocked

PROD = {"accuracy": "1.0", "valid_json_rate": "1.0"}


@pytest.fixture
def cluster():
    return FakeCluster()


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def registry():
    return FakeRegistry([make_version(v, PROD, status="active") for v in (1, 2, 3)], alias_version=1)


@pytest.fixture
def deployer(store, registry, cluster, clock, monkeypatch):
    s = Settings()
    monkeypatch.setattr(s, "deploy_health_timeout_s", 5)
    monkeypatch.setattr(s, "canary_steps", [10, 50, 100])
    monkeypatch.setattr(s, "canary_step_interval_s", 3)
    monkeypatch.setattr(s, "canary_min_requests", 5)
    monkeypatch.setattr(s, "canary_max_error_rate", 0.2)
    monkeypatch.setattr(s, "drain_timeout_s", 2)
    Deployer.reset()
    d = Deployer(
        state=store, registry=registry, launcher=cluster, http=cluster.client(), sleep=clock.sleep, clock=clock
    )
    yield d
    Deployer.reset()


def stable_version(store):
    r = store.get_routing()
    return r.stable.version if r.stable else None


def statuses(store):
    return {d["id"]: d["status"] for d in store.list_deploys()}


def test_first_deploy(deployer, store, cluster):
    res = deployer.deploy()
    assert res.ok and res.version == 1
    assert stable_version(store) == 1
    assert statuses(store) == {res.deploy_id: "live"}
    assert cluster.running_versions() == [1]
    assert store.get_rollout()["phase"] == "done"
    assert store.lock_holder() is None


def test_bluegreen_switch_then_stop_old(deployer, store, registry, cluster):
    first = deployer.deploy()
    registry.alias_version = 2  # promote v2
    store.incr_inflight(first.deploy_id)  # một request đang chạy trên bản cũ
    res = deployer.deploy()
    assert res.ok and res.version == 2
    assert stable_version(store) == 2
    assert store.get_routing().previous_version == 1
    assert statuses(store) == {first.deploy_id: "stopped", res.deploy_id: "live"}
    assert cluster.running_versions() == [2]  # API cũ đã tắt (sau khi hết thời gian drain)


def test_same_version_is_noop(deployer, cluster):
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
    first = deployer.deploy()
    deployer.registry.alias_version = 2
    cluster.behavior[2] = behavior
    res = deployer.deploy()
    assert not res.ok and reason in res.message
    assert stable_version(store) == 1  # routing không đổi
    assert statuses(store) == {first.deploy_id: "live", res.deploy_id: "failed"}
    assert cluster.running_versions() == [1]  # bản mới đã tắt, bản cũ vẫn chạy
    assert store.get_rollout()["phase"] == "failed"
    assert store.lock_holder() is None


def test_canary_goes_through_all_steps(deployer, store, registry, cluster, clock):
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
    deployer.deploy()
    registry.alias_version = 2

    def traffic():  # mỗi nhịp chờ: 2 request qua canary, 1 lỗi -> 50% lỗi
        canary = store.get_routing().canary
        if canary:
            store.record_result(canary.deploy_id, True)
            store.record_result(canary.deploy_id, False)

    clock.on_sleep = traffic
    res = deployer.deploy(strategy="canary")
    assert not res.ok and "tỉ lệ lỗi" in res.message
    r = store.get_routing()
    assert r.stable.version == 1 and r.canary is None and r.canary_weight == 0
    assert cluster.running_versions() == [1]


def test_canary_without_healthy_old_goes_bluegreen(deployer, store):
    res = deployer.deploy(strategy="canary")  # lần đầu: không có bản cũ để chia traffic
    assert res.ok and store.get_routing().canary_weight == 0


def test_locked_rollout_refused(deployer, store):
    with store.rollout_lock(60):
        with pytest.raises(RolloutLocked):
            deployer.deploy()


def test_explicit_version_and_rollback(deployer, store, registry, cluster):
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
    with pytest.raises(RolloutError, match="Chưa có version"):
        deployer.rollback()


def test_no_prod_alias(deployer, registry):
    registry.alias_version = None
    with pytest.raises(RolloutError, match="Chưa có version nào mang"):
        deployer.deploy()


def test_status(deployer, store, registry, cluster):
    assert "Chưa có bản nào nhận traffic" in deployer.status()["warnings"][0]
    first = deployer.deploy()
    store.heartbeat(first.deploy_id)
    st = deployer.status()
    assert st["warnings"] == []
    assert st["prod_version"] == 1 and st["routing"]["stable"]["version"] == 1
    [d] = st["deployments"]
    assert d["status"] == "live" and d["health"]["ok"] and d["process_running"] and d["last_heartbeat"]

    registry.alias_version = 2  # promote nhưng chưa deploy
    cluster.procs[int(d["pid"])]["running"] = False  # API chết
    warnings = deployer.status()["warnings"]
    assert any("không trả lời /health" in w for w in warnings)
    assert any("@prod là v2 nhưng đang phục vụ v1" in w for w in warnings)


def test_undeploy_all(deployer, store, cluster):
    deployer.deploy()
    stopped = deployer.undeploy_all()
    assert len(stopped) == 1
    assert store.get_routing().stable is None
    assert cluster.running_versions() == []
