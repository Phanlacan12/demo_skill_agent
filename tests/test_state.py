"""StateStore trên fakeredis: routing, deployment, khóa rollout, heartbeat, bộ đếm, sự kiện."""

import pytest

from skillops.state import RolloutLocked, Routing


def test_routing_empty(store):
    r = store.get_routing()
    assert r == Routing(stable=None, canary=None, canary_weight=0, previous_version=None, updated_at=None)


def test_set_stable_clears_canary(store):
    store.set_canary("v2-a", "http://127.0.0.1:8102", 2, 10)
    store.set_stable("v2-a", "http://127.0.0.1:8102", 2)
    r = store.get_routing()
    assert r.stable.deploy_id == "v2-a" and r.stable.version == 2
    assert r.canary is None and r.canary_weight == 0
    assert r.updated_at


def test_canary_routing(store):
    store.set_stable("v1-a", "http://127.0.0.1:8101", 1)
    store.set_canary("v2-b", "http://127.0.0.1:8102", 2, 50)
    r = store.get_routing()
    assert (r.stable.deploy_id, r.canary.deploy_id, r.canary_weight) == ("v1-a", "v2-b", 50)
    assert r.as_dict()["canary"] == {"deploy_id": "v2-b", "url": "http://127.0.0.1:8102", "version": 2}


def test_deploy_records(store):
    store.put_deploy("v1-a", version=1, port=8101, status="starting", started_at="2026-01-01T00:00:00")
    store.put_deploy("v2-b", version=2, port=8102, status="starting", started_at="2026-01-02T00:00:00")
    store.update_deploy("v1-a", status="live", pid=123)
    assert store.get_deploy("v1-a") == {
        "id": "v1-a",
        "version": "1",
        "port": "8101",
        "status": "live",
        "pid": "123",
        "started_at": "2026-01-01T00:00:00",
    }
    assert [d["id"] for d in store.list_deploys()] == ["v1-a", "v2-b"]
    assert store.get_deploy("missing") is None


def test_rollout_lock_is_exclusive(store):
    with store.rollout_lock(60):
        assert store.lock_holder()
        with pytest.raises(RolloutLocked):
            with store.rollout_lock(60):
                pass
    assert store.lock_holder() is None


def test_lock_not_released_if_taken_over(store):
    with store.rollout_lock(60):
        store.r.set(store.key("lock", "rollout"), "someone-else")  # khóa hết hạn, lần khác lấy
    assert store.lock_holder() == "someone-else"


def test_heartbeat_expires(store):
    store.heartbeat("v1-a", ttl=15)
    assert store.last_heartbeat("v1-a")
    assert 0 < store.r.ttl(store.key("alive", "v1-a")) <= 15
    store.r.delete(store.key("alive", "v1-a"))  # mô phỏng hết TTL
    assert store.last_heartbeat("v1-a") is None


def test_counters(store):
    store.incr_inflight("v1-a")
    store.incr_inflight("v1-a")
    store.decr_inflight("v1-a")
    assert store.inflight("v1-a") == 1
    for ok in (True, True, False):
        store.record_result("v1-a", ok)
    assert store.counts("v1-a") == (3, 1)
    assert store.counts("other") == (0, 0)


def test_events_newest_first(store):
    store.add_event("deploy.start", version=1)
    store.add_event("deploy.done", version=1, skipped=None)
    events = store.events()
    assert [e["event"] for e in events] == ["deploy.done", "deploy.start"]
    assert "skipped" not in events[0]
