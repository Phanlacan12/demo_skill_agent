"""Gateway: chọn upstream theo routing trong Redis (fakeredis), chuyển tiếp qua HTTP giả."""

import httpx
import pytest
from fastapi.testclient import TestClient

STABLE = ("v1-a", "http://127.0.0.1:8101", 1)
CANARY = ("v2-b", "http://127.0.0.1:8102", 2)


class Upstreams:
    """Hai API giả theo cổng; `down` là tập cổng không kết nối được."""

    def __init__(self):
        self.down: set[int] = set()
        self.seen: list[tuple[int, str, str | None]] = []

    def handler(self, request):
        if request.url.port in self.down:
            raise httpx.ConnectError("refused", request=request)
        self.seen.append((request.url.port, request.url.path, request.headers.get("x-request-id")))
        if request.url.path == "/boom":
            return httpx.Response(500, json={"detail": "boom"})
        return httpx.Response(200, json={"port": request.url.port, "body": request.content.decode()})


@pytest.fixture
def upstreams():
    return Upstreams()


@pytest.fixture
def make_client(store, upstreams, monkeypatch):
    import gateway

    def make(rand=0.5):
        gw = gateway.Gateway(state=store, http=httpx.Client(transport=httpx.MockTransport(upstreams.handler)))
        gw.rand = lambda: rand
        monkeypatch.setattr(gateway, "_gateway", gw)
        return TestClient(gateway.app)

    return make


def test_no_stable_returns_503(make_client):
    assert make_client().post("/v1/classify", json={"text": "x"}).status_code == 503


def test_forwards_to_stable(make_client, store, upstreams):
    store.set_stable(*STABLE)
    r = make_client().post("/v1/classify?a=1", json={"text": "x"}, headers={"X-Request-ID": "rid-1"})
    assert r.status_code == 200
    assert r.json() == {"port": 8101, "body": '{"text":"x"}'}
    assert r.headers["X-Upstream-Deployment"] == "v1-a" and r.headers["X-Upstream-Version"] == "1"
    assert r.headers["X-Request-ID"] == "rid-1"
    assert upstreams.seen == [(8101, "/v1/classify", "rid-1")]  # request_id đi xuống API phía sau
    assert store.inflight("v1-a") == 0 and store.counts("v1-a") == (1, 0)


@pytest.mark.parametrize("rand, weight, port", [(0.05, 10, 8102), (0.5, 10, 8101), (0.99, 100, 8102), (0.0, 0, 8101)])
def test_canary_weight(make_client, store, rand, weight, port):
    store.set_stable(*STABLE)
    store.set_canary(*CANARY, weight)
    assert make_client(rand).get("/health").json()["port"] == port


def test_switch_takes_effect_on_next_request(make_client, store):
    store.set_stable(*STABLE)
    client = make_client()
    assert client.get("/health").json()["port"] == 8101
    store.set_stable(*CANARY)
    assert client.get("/health").json()["port"] == 8102


def test_dead_canary_falls_back_to_stable(make_client, store, upstreams):
    store.set_stable(*STABLE)
    store.set_canary(*CANARY, 100)
    upstreams.down.add(8102)
    r = make_client().get("/health")
    assert r.status_code == 200 and r.json()["port"] == 8101
    assert store.counts("v2-b") == (1, 1)  # lỗi được tính cho canary -> deployer sẽ rút lại
    assert store.inflight("v2-b") == 0 and store.inflight("v1-a") == 0


def test_dead_stable_returns_502(make_client, store, upstreams):
    store.set_stable(*STABLE)
    upstreams.down.add(8101)
    assert make_client().get("/health").status_code == 502


def test_5xx_counted_as_error(make_client, store):
    store.set_stable(*STABLE)
    assert make_client().get("/boom").status_code == 500
    assert store.counts("v1-a") == (1, 1)


def test_uses_last_routing_when_redis_fails(make_client, store, monkeypatch):
    import redis

    store.set_stable(*STABLE)
    client = make_client()
    assert client.get("/health").status_code == 200

    def broken(*_a, **_k):
        raise redis.ConnectionError("down")

    monkeypatch.setattr(store.r, "hgetall", broken)
    monkeypatch.setattr(store.r, "incr", broken)
    monkeypatch.setattr(store.r, "decr", broken)
    assert client.get("/health").json()["port"] == 8101


def test_gateway_health(make_client, store):
    store.set_stable(*STABLE)
    body = make_client().get("/gateway/health").json()
    assert body["ok"] and body["routing"]["stable"]["deploy_id"] == "v1-a"
