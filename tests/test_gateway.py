"""Gateway của project: định tuyến /<skill>/... theo routing trong Redis (fakeredis)."""

import httpx
import pytest
import redis
from conftest import SKILL
from fastapi.testclient import TestClient

from skillops.deploy.gateway import Gateway, GatewayApp

STABLE = ("v1-a", "http://127.0.0.1:8101", 1)
CANARY = ("v2-b", "http://127.0.0.1:8102", 2)
P = f"/{SKILL}"  # tiền tố của skill trên gateway


class Upstreams:
    """Hai API giả theo cổng; `down` là tập cổng không kết nối được."""

    def __init__(self):
        """Chưa cổng nào hỏng, chưa nhận request nào."""
        self.down = set()
        self.seen = []

    def handler(self, request):
        """Trả về cổng và body đã nhận; /boom trả 500."""
        if request.url.port in self.down:
            raise httpx.ConnectError("refused", request=request)
        self.seen.append(
            (request.url.port, request.url.path, request.headers.get("x-request-id"))
        )
        if request.url.path == "/boom":
            return httpx.Response(500, json={"detail": "boom"})
        body = {"port": request.url.port, "body": request.content.decode()}
        return httpx.Response(200, json=body)


@pytest.fixture
def upstreams():
    """API giả phía sau gateway."""
    return Upstreams()


@pytest.fixture(autouse=True)
def registered(cfg, project_store):
    """Skill ví dụ đã được deploy vào project (gateway nhận /<skill>/...)."""
    project_store.register(cfg)


@pytest.fixture
def make_client(project, project_store, upstreams):
    """Dựng TestClient của gateway; rand cố định để chọn canary chắc chắn."""

    def make(rand=0.5):
        """Gateway với rand trả về giá trị cho trước."""
        http = httpx.Client(transport=httpx.MockTransport(upstreams.handler))
        gateway = Gateway(project, state=project_store, http=http, rand=lambda: rand)
        return TestClient(GatewayApp(project, gateway).build())

    return make


def test_unknown_skill_returns_404(make_client):
    """Skill chưa được deploy vào project: 404, kèm danh sách skill của project."""
    r = make_client().post("/khac/v1/classify", json={"text": "x"})
    assert r.status_code == 404 and r.json()["skills"] == [P]
    assert make_client().get("/").status_code == 404


def test_no_stable_returns_503(make_client):
    """Skill có trong project nhưng chưa có bản nào phục vụ: 503."""
    assert make_client().post(f"{P}/v1/classify", json={"text": "x"}).status_code == 503


def test_forwards_to_stable(make_client, store, upstreams):
    """Chuyển tiếp nguyên query, body, request_id; trả header upstream."""
    store.set_stable(*STABLE)
    r = make_client().post(
        f"{P}/v1/classify?a=1", json={"text": "x"}, headers={"X-Request-ID": "rid-1"}
    )
    assert r.status_code == 200
    assert r.json() == {"port": 8101, "body": '{"text":"x"}'}
    assert r.headers["X-Upstream-Deployment"] == "v1-a"
    assert r.headers["X-Upstream-Version"] == "1"
    assert r.headers["X-Request-ID"] == "rid-1"
    assert upstreams.seen == [(8101, "/v1/classify", "rid-1")]  # đã cắt tiền tố
    assert store.traffic.inflight("v1-a") == 0
    assert store.traffic.counts("v1-a") == (1, 0)


@pytest.mark.parametrize(
    "rand, weight, port",
    [(0.05, 10, 8102), (0.5, 10, 8101), (0.99, 100, 8102), (0.0, 0, 8101)],
)
def test_canary_weight(make_client, store, rand, weight, port):
    """canary_weight % request đi tới canary."""
    store.set_stable(*STABLE)
    store.set_canary(*CANARY, weight)
    assert make_client(rand).get(f"{P}/health").json()["port"] == port


def test_switch_takes_effect_on_next_request(make_client, store):
    """Đổi routing trong Redis: request kế tiếp đi bản mới."""
    store.set_stable(*STABLE)
    client = make_client()
    assert client.get(f"{P}/health").json()["port"] == 8101
    store.set_stable(*CANARY)
    assert client.get(f"{P}/health").json()["port"] == 8102


def test_dead_canary_falls_back_to_stable(make_client, store, upstreams):
    """Canary không kết nối được: thử lại sang stable, lỗi tính cho canary."""
    store.set_stable(*STABLE)
    store.set_canary(*CANARY, 100)
    upstreams.down.add(8102)
    r = make_client().get(f"{P}/health")
    assert r.status_code == 200 and r.json()["port"] == 8101
    assert store.traffic.counts("v2-b") == (1, 1)
    assert store.traffic.inflight("v2-b") == 0 and store.traffic.inflight("v1-a") == 0


def test_dead_stable_returns_502(make_client, store, upstreams):
    """Stable không kết nối được và không còn bản nào khác: 502."""
    store.set_stable(*STABLE)
    upstreams.down.add(8101)
    assert make_client().get(f"{P}/health").status_code == 502


def test_5xx_counted_as_error(make_client, store):
    """Lỗi 5xx của API được tính là lỗi (đánh giá canary)."""
    store.set_stable(*STABLE)
    assert make_client().get(f"{P}/boom").status_code == 500
    assert store.traffic.counts("v1-a") == (1, 1)


def test_uses_last_routing_when_redis_fails(
    make_client, store, project_store, monkeypatch
):
    """Redis lỗi: dùng routing đọc được lần cuối, bỏ qua bộ đếm."""
    store.set_stable(*STABLE)
    client = make_client()
    assert client.get(f"{P}/health").status_code == 200

    def broken(*_args, **_kwargs):
        """Redis mất kết nối."""
        raise redis.ConnectionError("down")

    for name in ("hgetall", "incr", "decr"):  # cả danh sách skill lẫn routing
        monkeypatch.setattr(project_store.r, name, broken)
    assert client.get(f"{P}/health").json()["port"] == 8101


def test_gateway_health(make_client, store):
    """GET /gateway/health trả routing hiện tại."""
    store.set_stable(*STABLE)
    body = make_client().get("/gateway/health").json()
    assert body["ok"] and body["project"] == "van-thu"
    assert body["skills"][SKILL]["stable"]["deploy_id"] == "v1-a"


def test_two_skills_in_one_project(make_client, store, project_store, cfg):
    """Hai skill cùng project: mỗi tiền tố đi tới API của skill đó."""
    from dataclasses import replace

    other = replace(cfg, skill=replace(cfg.skill, name="tom-tat"))
    project_store.register(other)
    store.set_stable(*STABLE)
    project_store.skill("tom-tat").set_stable("v7-c", "http://127.0.0.1:8103", 7)
    client = make_client()
    assert client.get(f"{P}/health").json()["port"] == 8101
    r = client.get("/tom-tat/health")
    assert r.json()["port"] == 8103 and r.headers["X-Upstream-Version"] == "7"
