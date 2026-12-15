"""StateStore (fakeredis): skill của project, routing, deployment, khóa, heartbeat."""

import fakeredis
import pytest
from conftest import GROUP, PROJECTS, SKILL

from skillops.deploy.project import ProjectLoader
from skillops.deploy.state import (
    DeployStatus,
    RedisClients,
    RolloutLocked,
    Routing,
    SkillState,
    StateStore,
)


def test_store_is_config_singleton(project, project_store, store):
    """StateStore(project) ở chỗ khác nhận đúng bản của fixture; key theo project."""
    assert StateStore(project) is project_store
    assert project_store.skill(GROUP) is store
    assert store.key("routing") == "skillops:van-thu:phan-loai-van-ban@1.0.0:routing"
    assert project_store.ping()


def test_register_skill(project_store):
    """deploy ghi nhóm <skill>@<agentVersion> vào project (không có gì của dev)."""
    assert not project_store.skills()
    project_store.register(GROUP)
    info = project_store.skills()[GROUP]
    assert "config" not in info
    assert info["uri"] == "skills:/phan-loai-van-ban@prod"
    assert (info["skill"], info["agent_version"]) == (SKILL, "1.0.0")
    project_store.unregister(GROUP)
    assert not project_store.skills()


def test_front_state_card_and_affinity(store):
    """Card của nhóm và affinity msg: / task: (tự hết hạn)."""
    assert store.front.get_card() is None
    store.front.set_card({"name": "agent"})
    assert store.front.get_card() == {"name": "agent"}
    store.front.set_affinity("task", "t1", "v2-abc", ttl=60)
    assert store.front.get_affinity("task", "t1") == "v2-abc"
    assert store.r.ttl(store.key("task", "t1")) <= 60
    assert store.front.get_affinity("task", "") is None


def test_heartbeat_carries_task_counts(store):
    """Heartbeat kèm số task (deployer dùng để drain)."""
    store.traffic.heartbeat("d1")
    assert store.traffic.tasks("d1") is None
    store.traffic.heartbeat("d1", {"active": 2, "completed": 5})
    assert store.traffic.tasks("d1") == {"active": 2, "completed": 5}


def test_two_projects_share_one_redis():
    """Hai project cùng Redis: tiền tố khác nhau nên không đụng nhau."""
    client = fakeredis.FakeRedis(decode_responses=True)
    loader = ProjectLoader()
    a = loader.load(PROJECTS / "van-thu.yaml", env_file=False)
    b = loader.load(PROJECTS / "thu-nghiem.yaml", env_file=False)
    sa = SkillState(client, f"skillops:{a.project}:{SKILL}:")
    sb = SkillState(client, f"skillops:{b.project}:{SKILL}:")
    sa.set_stable("v1-a", "http://127.0.0.1:8101", 1)
    sb.set_stable("v2-b", "http://127.0.0.1:8201", 2)
    assert sa.get_routing().stable.version == 1
    assert sb.get_routing().stable.version == 2


def test_used_ports_cover_all_skills(project_store):
    """Cổng đang dùng tính trên mọi skill của project."""
    project_store.register(SKILL)
    project_store.skill(SKILL).put_deploy("v1-a", port=8101, status="live")
    project_store.skill(SKILL).put_deploy("v0-z", port=8100, status="stopped")
    assert project_store.used_ports() == {8101}


def test_redis_clients_reuse_and_override():
    """RedisClients: mỗi url một client; put đặt client giả."""
    fake = fakeredis.FakeRedis(decode_responses=True)
    RedisClients().put("redis://x:1/0", fake)
    assert RedisClients().get("redis://x:1/0") is fake
    real = RedisClients().get("redis://127.0.0.1:9/0")
    assert RedisClients().get("redis://127.0.0.1:9/0") is real


def test_routing_empty(store):
    """Chưa có gì: không bản nào nhận traffic."""
    assert store.get_routing() == Routing(
        stable=None,
        canary=None,
        canary_weight=0,
        previous_version=None,
        updated_at=None,
    )


def test_set_stable_clears_canary(store):
    """set_stable xóa canary trong cùng một lệnh."""
    store.set_canary("v2-a", "http://127.0.0.1:8102", 2, 10)
    store.set_stable("v2-a", "http://127.0.0.1:8102", 2)
    r = store.get_routing()
    assert r.stable.deploy_id == "v2-a" and r.stable.version == 2
    assert r.canary is None and r.canary_weight == 0
    assert r.updated_at


def test_canary_routing(store):
    """Stable + canary cùng lúc, as_dict để in JSON."""
    store.set_stable("v1-a", "http://127.0.0.1:8101", 1)
    store.set_canary("v2-b", "http://127.0.0.1:8102", 2, 50)
    r = store.get_routing()
    assert (r.stable.deploy_id, r.canary.deploy_id, r.canary_weight) == (
        "v1-a",
        "v2-b",
        50,
    )
    assert r.as_dict()["canary"] == {
        "deploy_id": "v2-b",
        "url": "http://127.0.0.1:8102",
        "version": 2,
    }


def test_clear_routing(store):
    """clear_routing: không còn stable lẫn canary."""
    store.set_stable("v1-a", "http://127.0.0.1:8101", 1)
    store.set_canary("v2-b", "http://127.0.0.1:8102", 2, 50)
    store.clear_routing()
    r = store.get_routing()
    assert r.stable is None and r.canary is None and r.canary_weight == 0


def test_deploy_records(store):
    """Ghi / đọc / liệt kê deployment, cũ trước mới sau."""
    store.put_deploy(
        "v1-a", version=1, port=8101, status="starting", started_at="2026-01-01"
    )
    store.put_deploy(
        "v2-b", version=2, port=8102, status="starting", started_at="2026-01-02"
    )
    store.update_deploy("v1-a", status=DeployStatus.LIVE, pid=123)
    store.update_deploy("v2-b", status=DeployStatus.FAILED)
    assert store.get_deploy("v1-a") == {
        "id": "v1-a",
        "version": "1",
        "port": "8101",
        "status": "live",
        "pid": "123",
        "started_at": "2026-01-01",
    }
    assert [d["id"] for d in store.list_deploys()] == ["v1-a", "v2-b"]
    assert [d["id"] for d in store.active_deploys()] == ["v1-a"]
    assert store.get_deploy("missing") is None


def test_rollout_lock_is_exclusive(store):
    """Mỗi lúc một lần triển khai; xong thì nhả khóa."""
    with store.rollout_lock(60):
        assert store.lock_holder()
        with pytest.raises(RolloutLocked):
            with store.rollout_lock(60):
                pytest.fail("không được vào khóa thứ hai")
    assert store.lock_holder() is None


def test_lock_not_released_if_taken_over(store):
    """Khóa đã hết hạn và bị lần khác lấy: không xóa khóa của người khác."""
    with store.rollout_lock(60):
        store.r.set(store.key("lock", "rollout"), "someone-else")
    assert store.lock_holder() == "someone-else"


def test_heartbeat_expires(store):
    """Heartbeat có TTL; hết hạn thì coi như API đã chết."""
    store.traffic.heartbeat("v1-a", ttl=15)
    assert store.traffic.last_heartbeat("v1-a")
    assert 0 < store.r.ttl(store.key("alive", "v1-a")) <= 15
    store.r.delete(store.key("alive", "v1-a"))  # mô phỏng hết TTL
    assert store.traffic.last_heartbeat("v1-a") is None


def test_counters(store):
    """inflight (drain) và request / lỗi (canary)."""
    traffic = store.traffic
    traffic.incr_inflight("v1-a")
    traffic.incr_inflight("v1-a")
    traffic.decr_inflight("v1-a")
    assert traffic.inflight("v1-a") == 1
    for ok in (True, True, False):
        traffic.record_result("v1-a", ok)
    assert traffic.counts("v1-a") == (3, 1)
    assert traffic.counts("other") == (0, 0)


def test_events_newest_first(store):
    """Sự kiện mới nhất trước; trường None không được ghi."""
    store.add_event("deploy.start", version=1)
    store.add_event("deploy.done", version=1, skipped=None)
    events = store.events()
    assert [e["event"] for e in events] == ["deploy.done", "deploy.start"]
    assert "skipped" not in events[0]
