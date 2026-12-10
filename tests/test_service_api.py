"""SkillService và API, dùng registry giả trả về thư mục skill v3 trên máy."""

import threading

import pytest
from fakes import FakeRegistry, make_version
from fastapi.testclient import TestClient

from skillops.service import SkillService

TEXT = "Báo cáo sự cố phần mềm eOffice không gửi được văn bản"


def make_service(registry):
    s = SkillService.__new__(SkillService)  # bỏ qua Singleton và MlflowClient thật
    s.registry, s._current, s._reload_lock = registry, None, threading.Lock()
    return s


@pytest.fixture
def registry(skill_dir):
    return FakeRegistry([make_version(3, {"skill_version": "3"}, status="active")], alias_version=3, pull_dir=skill_dir)


@pytest.fixture
def service(registry):
    return make_service(registry)


def test_reload_without_prod_alias_fails():
    with pytest.raises(RuntimeError, match="Chưa có version nào"):
        make_service(FakeRegistry()).reload()


def test_reload_and_info(service, registry):
    loaded = service.reload()
    assert loaded.version == 3 and loaded.skill_version == "3"
    assert registry.calls == [("pull", 3)]
    assert service.info() == {
        "skill": "skills:/phan-loai-van-ban@prod",
        "tracking_uri": registry.settings.tracking_uri,
        "version": 3,
        "skill_version": "3",
        "digest": "abc123def4567890",
    }


def test_current_loads_lazily_once(service, registry):
    first = service.current
    assert service.current is first
    assert registry.calls == [("pull", 3)]


def test_classify(service):
    out = service.classify(TEXT)
    assert out["don_vi"] == "Phòng Kỹ thuật - CNTT"
    assert out["skill_version"] == 3 and out["valid_json"] is True


# ---------- API ----------
@pytest.fixture
def client(service, monkeypatch):
    import api

    monkeypatch.setattr(api, "SkillService", lambda: service)
    with TestClient(api.app) as c:  # chạy lifespan -> reload()
        yield c


def test_health(client):
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json()["version"] == 3


def test_classify_endpoint(client):
    r = client.post("/v1/classify", json={"text": TEXT})
    assert r.status_code == 200
    assert r.json() == {"don_vi": "Phòng Kỹ thuật - CNTT", "ly_do": "sự cố, phần mềm", "skill_version": 3}


def test_classify_validates_body(client):
    assert client.post("/v1/classify", json={}).status_code == 422


def test_request_id_header(client):
    assert client.get("/health", headers={"X-Request-ID": "abc"}).headers["X-Request-ID"] == "abc"
    assert len(client.get("/health").headers["X-Request-ID"]) == 12


def test_admin_reload(client, registry):
    assert client.post("/admin/reload").status_code == 200
    assert registry.calls.count(("pull", 3)) == 2  # lifespan + reload
