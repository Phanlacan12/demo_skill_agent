"""Gateway = mặt tiền của agent: BE chỉ thấy MỘT agent (docs/chuan-hoa-a2a.md, mục 2).

Hai bản build A2A thật (A2ACore + app JSON-RPC của skillops) đứng sau gateway; Redis
giả (fakeredis). BE giả chỉ gọi địa chỉ của gateway và kiểm 8 bất biến I1–I8: card
và health, xác thực, idempotent theo messageId, affinity task khi đổi bản / canary,
sức chứa, mã lỗi của hợp đồng. Mọi response và callback được kiểm theo schema.
"""

import json

import httpx
import pytest
from conftest import A2A_KEY, GROUP, SKILL
from fakes import agent_card
from fastapi.testclient import TestClient

from skillops.a2a.card import AgentCard
from skillops.a2a.core import A2ACore, Outcome, RpcCode, State
from skillops.a2a.schema import ContractSchema
from skillops.a2a.server import ServerSettings, create_app
from skillops.deploy.gateway import Gateway, GatewayApp
from skillops.deploy.state import DeployStatus

BASE = f"/{SKILL}/1.0.0"
AGENT = (SKILL, "1.0.0")


class Build:
    """Một bản build agent A2A thật; task giữ ở SUBMITTED cho tới khi `finish`."""

    def __init__(self, deploy_id, port, version):
        """Card của agent (cùng khai báo cho mọi bản build), lõi task, app JSON-RPC."""
        self.deploy_id, self.port, self.version = deploy_id, port, version
        self.callbacks = []
        self.pending = []
        self.core = A2ACore(
            AgentCard(agent_card(*AGENT)),
            lambda task: Outcome(True, ("result",)),
            lambda push: self,
            start=self.pending.append,
        )
        settings = ServerSettings(f"http://127.0.0.1:{port}", (A2A_KEY,))
        self.client = TestClient(create_app(settings, self.core))
        self.up = True

    def send(self, body):
        """Notifier: ghi lại callback."""
        self.callbacks.append(body)

    def finish(self):
        """Chạy hết các task đang chờ."""
        while self.pending:
            self.pending.pop(0)()

    @property
    def url(self):
        """Địa chỉ nội bộ của bản build."""
        return f"http://127.0.0.1:{self.port}"


class Cluster:
    """Chuyển request httpx của gateway tới đúng bản build theo cổng."""

    def __init__(self):
        """Chưa có bản nào."""
        self.builds = {}

    def add(self, deploy_id, port, version):
        """Thêm một bản build."""
        self.builds[port] = Build(deploy_id, port, version)
        return self.builds[port]

    def handler(self, request):
        """Gửi tới TestClient của bản ở cổng đích; bản đã tắt: lỗi kết nối."""
        build = self.builds.get(request.url.port)
        if build is None or not build.up:
            raise httpx.ConnectError("refused", request=request)
        r = build.client.request(
            request.method,
            request.url.path,
            content=request.content,
            headers=dict(request.headers),
        )
        return httpx.Response(r.status_code, content=r.content, headers=r.headers)


@pytest.fixture
def cluster():
    """Các bản build A2A thật."""
    return Cluster()


@pytest.fixture
def make_gateway(project, project_store, cluster):
    """Gateway của project; rand cố định để chọn canary có chủ đích."""

    def make(rand=0.5):
        """TestClient của gateway (BE chỉ gọi tới đây)."""
        http = httpx.Client(transport=httpx.MockTransport(cluster.handler))
        gw = Gateway(project, state=project_store, http=http, rand=lambda: rand)
        return TestClient(GatewayApp(project, gw).build())

    return make


def deploy(store, build, role="stable", weight=0):
    """Ghi bản build vào Redis như deployer: deploy record, routing, card."""
    store.put_deploy(
        build.deploy_id,
        version=build.version,
        url=build.url,
        port=build.port,
        status=DeployStatus.LIVE,
    )
    if role == "stable":
        store.set_stable(build.deploy_id, build.url, build.version)
    else:
        store.set_canary(build.deploy_id, build.url, build.version, weight)
    store.front.set_card(agent_card(*AGENT))


@pytest.fixture
def agent(project_store, store, cluster, make_gateway):
    """Nhóm phan-loai-van-ban@1.0.0 có bản v1 stable; trả (gateway, v1)."""
    project_store.register(GROUP)
    v1 = cluster.add("v1-a", 8101, 1)
    deploy(store, v1)
    return make_gateway(), v1


def rpc(method, params, rid="1"):
    """Thân JSON-RPC."""
    return {"jsonrpc": "2.0", "id": rid, "method": method, "params": params}


def send_params(mid="m-1", version="1.0.0"):
    """params của SendMessage với lệnh ar.run.v1 hợp lệ."""
    cmd = {
        "schema": "ar.run.v1",
        "operation": "run",
        "agentCode": SKILL,
        "agentVersion": version,
        "correlation": {"jobId": "J1", "commandId": "100000000000000101", "attempt": 1},
        "limits": {"deadline": "2030-01-01T00:00:00Z"},
        "inputs": [],
        "output": {
            "expiresAt": "2030-01-01T00:00:00Z",
            "slots": [{"name": "result", "url": "http://s3/r", "maxBytes": 1024}],
        },
        "errorOutput": {"url": "http://s3/e", "maxBytes": 1024},
    }
    return {
        "message": {
            "messageId": mid,
            "role": "ROLE_USER",
            "parts": [{"mediaType": "application/json", "data": cmd}],
        },
        "configuration": {"pushNotificationConfig": {"url": "http://cb", "token": "t"}},
    }


def call(gw, method, params, key=A2A_KEY, path=BASE):
    """BE gọi /a2a của agent qua gateway; trả (HTTP status, JSON)."""
    r = gw.post(f"{path}/a2a", json=rpc(method, params), headers={"X-API-Key": key})
    return r.status_code, r.json()


def check(body):
    """Response JSON-RPC đúng hợp đồng."""
    ContractSchema().check("JsonRpcResponse", body)
    return body


# ---------- I1, I2: card + health ----------
def test_card_and_health_are_the_agent(agent):
    """Card do gateway trả, interface trỏ về gateway; health UP."""
    gw, _ = agent
    card = gw.get(f"{BASE}/.well-known/agent-card.json").json()
    ContractSchema().check("AgentCard", card)
    assert card["supportedInterfaces"] == [
        {"url": f"http://gw.test:8000{BASE}/a2a", "protocolBinding": "JSONRPC"}
    ]
    assert gw.get(f"{BASE}/health").json()["status"] == "UP"
    # bí danh /<skill>/ trỏ agent_version hiện hành của project
    alias = gw.get(f"/{SKILL}/.well-known/agent-card.json").json()
    assert alias == card


def test_unknown_agent_and_down_agent(project_store, store, make_gateway):
    """Agent chưa deploy: 404; nhóm có nhưng không còn bản: health DOWN, -32005."""
    gw = make_gateway()
    assert gw.get(f"{BASE}/health").status_code == 404
    project_store.register(GROUP)
    status, body = call(gw, "SendMessage", send_params())  # chưa có card
    assert (status, body["error"]["code"], body["id"]) == (200, RpcCode.BUSY, "1")
    assert call(gw, "GetTask", {"id": "x"}, key="sai")[0] == 401
    store.front.set_card(agent_card(*AGENT))
    assert gw.get(f"{BASE}/health").status_code == 503
    status, body = call(gw, "SendMessage", send_params())
    assert status == 200 and check(body)["error"]["code"] == RpcCode.BUSY
    assert body["id"] == "1"  # lỗi do gateway tự trả vẫn mang id của BE


# ---------- I3, I8: xác thực, khuôn ----------
@pytest.mark.parametrize("key", ["", "sai" * 15])
def test_wrong_key_like_agent(agent, key):
    """Sai / thiếu X-API-Key: 401 + -32001, như agent mẫu."""
    status, body = call(agent[0], "GetTask", {"id": "x"}, key=key)
    assert status == 401 and body["error"]["code"] == RpcCode.TASK_NOT_FOUND


def test_protocol_errors_use_contract_codes(agent):
    """Sai agentVersion -32602; phương thức lạ -32601; thân quá lớn 413."""
    gw, _ = agent
    _, body = call(gw, "SendMessage", send_params(version="9.9.9"))
    assert check(body)["error"]["code"] == RpcCode.INVALID_PARAMS
    _, body = call(gw, "Ping", {})
    assert body["error"]["code"] == RpcCode.METHOD_NOT_FOUND
    big = send_params()
    big["message"]["parts"][0]["data"]["options"] = {"x": "a" * 300000}
    assert call(gw, "SendMessage", big)[0] == 413


# ---------- I4, I5: một agent dù có nhiều bản build ----------
def test_tasks_stay_with_their_build_across_switch(agent, store, cluster):
    """Đổi bản (blue-green): task cũ vẫn ở bản cũ; task mới sang bản mới; BE không
    thấy gì khác (card giữ nguyên)."""
    gw, v1 = agent
    card_before = gw.get(f"{BASE}/.well-known/agent-card.json").content
    _, body = call(gw, "SendMessage", send_params("m-1"))
    old_task = check(body)["result"]["id"]
    assert body["result"]["status"]["state"] == State.SUBMITTED

    v2 = cluster.add("v2-b", 8102, 2)
    deploy(store, v2)  # mọi task mới sang v2
    store.update_deploy(v1.deploy_id, status=DeployStatus.DRAINING)

    _, body = call(gw, "SendMessage", send_params("m-2"))
    new_task = body["result"]["id"]
    assert v2.core.registry.get(new_task) and not v1.core.registry.get(new_task)
    # gửi lặp messageId cũ sau khi đổi bản: vẫn đúng task cũ (I4)
    _, body = call(gw, "SendMessage", send_params("m-1"))
    assert body["result"]["id"] == old_task
    # GetTask / CancelTask của task cũ về đúng bản cũ (I5)
    v1.finish()
    _, body = call(gw, "GetTask", {"id": old_task})
    assert check(body)["result"]["status"]["state"] == State.COMPLETED
    _, body = call(gw, "CancelTask", {"id": new_task})
    assert body["result"]["status"]["state"] == State.CANCELED
    assert v2.core.registry.get(new_task).canceled
    assert gw.get(f"{BASE}/.well-known/agent-card.json").content == card_before
    for cb in v1.callbacks + v2.callbacks:
        ContractSchema().check("StatusUpdateEvent", cb)


@pytest.fixture
def canary(project_store, store, cluster):
    """Nhóm có v1 stable và v2 canary 10%; trả (v1, v2)."""
    project_store.register(GROUP)
    v1, v2 = cluster.add("v1-a", 8101, 1), cluster.add("v2-b", 8102, 2)
    deploy(store, v1)
    deploy(store, v2, role="canary", weight=10)
    return v1, v2


@pytest.mark.parametrize("rand, expect", [(0.05, "v2-b"), (0.5, "v1-a")])
def test_canary_splits_only_new_tasks(canary, store, make_gateway, rand, expect):
    """Canary 10%: task mới chia theo rand; GetTask luôn về bản giữ task."""
    v1, v2 = canary
    gw = make_gateway(rand)
    _, body = call(gw, "SendMessage", send_params())
    task = body["result"]["id"]
    owner = next(b for b in (v1, v2) if b.core.registry.get(task))
    assert owner.deploy_id == expect
    store.set_canary(None, None, None, 0)  # rút canary: task đã giao vẫn hỏi được
    _, body = call(gw, "GetTask", {"id": task})
    assert body["result"]["id"] == task


def test_lost_build_means_lost_task(agent):
    """Bản giữ task đã chết: GetTask -32001 (nền tảng giao lại theo hợp đồng)."""
    gw, v1 = agent
    _, body = call(gw, "SendMessage", send_params())
    task = body["result"]["id"]
    v1.up = False
    _, body = call(gw, "GetTask", {"id": task})
    assert check(body)["error"]["code"] == RpcCode.TASK_NOT_FOUND
    _, body = call(gw, "GetTask", {"id": "khong-co"})
    assert body["error"]["code"] == RpcCode.TASK_NOT_FOUND


def test_new_task_falls_back_to_stable(project_store, store, cluster, make_gateway):
    """Canary được chọn nhưng không nối được: thử stable (chưa gửi nên an toàn)."""
    project_store.register(GROUP)
    v1, v2 = cluster.add("v1-a", 8101, 1), cluster.add("v2-b", 8102, 2)
    deploy(store, v1)
    deploy(store, v2, role="canary", weight=100)
    v2.up = False
    gw = make_gateway(0.0)
    _, body = call(gw, "SendMessage", send_params())
    assert v1.core.registry.get(body["result"]["id"])
    req, err = store.traffic.counts("v2-b")
    assert (req, err) == (1, 1)  # lỗi của canary được đếm (đánh giá canary)
    v1.up = False
    _, body = call(gw, "SendMessage", send_params("m-9"))
    assert body["error"]["code"] == RpcCode.BUSY


# ---------- I6: sức chứa ----------
def test_busy_build_is_busy_agent(agent):
    """Bản build đủ maxActiveTasks: BE nhận -32005 như từ agent mẫu."""
    gw, _ = agent
    for mid in ("a", "b"):
        assert "result" in call(gw, "SendMessage", send_params(mid))[1]
    _, body = call(gw, "SendMessage", send_params("c"))
    assert body["error"]["code"] == RpcCode.BUSY


def test_gateway_routes(agent):
    """/gateway/health liệt kê agent; đường dẫn lạ: 404 kèm danh sách agent."""
    gw, _ = agent
    health = gw.get("/gateway/health").json()
    assert health["ok"] and GROUP in health["agents"]
    r = gw.get("/khong-co/a2a")
    assert r.status_code == 404 and json.loads(r.content)["agents"] == [GROUP]
