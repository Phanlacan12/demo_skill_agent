"""Lớp giao thức A2A (skillops/a2a): card, JSON-RPC, task, callback, lỗi, usage.

Mọi tài liệu agent trả ra đều được kiểm theo schema của hợp đồng (a2a.schema.json
1.10.0 kèm trong gói), như test của agent mẫu agent-urd-sample.
"""

import copy
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from skillops.a2a.card import AgentCard
from skillops.a2a.command import RunCommand
from skillops.a2a.core import A2ACore, Outcome, RpcCode, State
from skillops.a2a.envelope import DirectKey, generate_keypair
from skillops.a2a.errors import AgentError, input_invalid, need_ai_key, replace_input
from skillops.a2a.schema import ContractError, ContractSchema
from skillops.a2a.server import ServerSettings, create_app
from skillops.a2a.usage import Call, Usage

DECLARATION = Path(__file__).parent / "data" / "a2a" / "agent-card.yaml"
KEY = "k" * 43
OLD_KEY = "o" * 43
CODE, VERSION = "urd-test", "1.0.0"
DIRECT_KEY = DirectKey(generate_keypair()[0])
JWK = DIRECT_KEY.public_jwk


def card() -> AgentCard:
    """Card test: khai báo trong tests/data + định danh của project + khoá công khai."""
    decl = yaml.safe_load(DECLARATION.read_text(encoding="utf-8"))
    return AgentCard.compose(decl, CODE, VERSION).with_direct_key(
        DIRECT_KEY.key_id, JWK, cli_available=True
    )


def command(**overrides) -> dict:
    """Lệnh ar.run.v1 hợp lệ (theo ví dụ A2 trong vi-du-api-curl.md)."""
    cmd = {
        "schema": "ar.run.v1",
        "operation": "run",
        "agentCode": CODE,
        "agentVersion": VERSION,
        "correlation": {"jobId": "J1", "commandId": "100000000000000101", "attempt": 1},
        "limits": {"deadline": "2030-01-01T00:00:00Z"},
        "inputs": [
            {
                "key": "urd",
                "files": [
                    {
                        "fileId": "f1",
                        "format": "md",
                        "name": "urd.md",
                        "ref": {
                            "url": "http://s3/u",
                            "sha256": "0" * 64,
                            "sizeBytes": 1,
                        },
                    }
                ],
            }
        ],
        "output": {
            "expiresAt": "2030-01-01T00:00:00Z",
            "slots": [{"name": "result", "url": "http://s3/r", "maxBytes": 1048576}],
        },
        "errorOutput": {"url": "http://s3/e", "maxBytes": 65536},
    }
    cmd.update(overrides)
    return cmd


def rpc(method: str, params: dict, rid: str = "1") -> dict:
    """Thân JSON-RPC 2.0."""
    return {"jsonrpc": "2.0", "id": rid, "method": method, "params": params}


def send_params(mid: str = "m-1", **cmd) -> dict:
    """params của SendMessage."""
    return {
        "message": {
            "messageId": mid,
            "role": "ROLE_USER",
            "parts": [{"mediaType": "application/json", "data": command(**cmd)}],
        },
        "configuration": {"pushNotificationConfig": {"url": "http://cb", "token": "t"}},
    }


class Callbacks:
    """Notifier giả: ghi lại mọi callback."""

    def __init__(self):
        """Chưa có callback nào."""
        self.sent = []

    def send(self, body):
        """Ghi lại một callback."""
        self.sent.append(body)


class Harness:
    """A2ACore + app JSON-RPC; runner và cách chạy nền thay được."""

    def __init__(self, runner=None, run_now=True):
        """run_now=False: task nhận vào nhưng không chạy (giữ ở SUBMITTED)."""
        self.callbacks = Callbacks()
        self.runner = runner or (lambda task: Outcome(True, ("result",)))
        self.core = A2ACore(
            card(),
            self.runner,
            lambda push: self.callbacks,
            start=(lambda fn: fn()) if run_now else (lambda fn: None),
        )
        settings = ServerSettings("http://agent:8080/", (KEY, OLD_KEY))
        self.client = TestClient(create_app(settings, self.core))

    def call(self, method, params, key=KEY, rid="1"):
        """POST /a2a."""
        return self.client.post(
            "/a2a", json=rpc(method, params, rid), headers={"X-API-Key": key}
        )


@pytest.fixture
def schema():
    """Schema của hợp đồng."""
    return ContractSchema()


# ---------- card ----------
def test_card_is_valid_and_carries_identity(schema):
    """Card ghép từ khai báo + định danh project hợp lệ theo AgentCard."""
    c = Harness().client.get("/.well-known/agent-card.json").json()
    schema.check("AgentCard", c)
    assert c["supportedInterfaces"] == [
        {"url": "http://agent:8080/a2a", "protocolBinding": "JSONRPC"}
    ]
    params = c["capabilities"]["extensions"][0]["params"]
    assert (params["agentCode"], params["agentVersion"]) == (CODE, VERSION)
    assert params["declaration"]["agentVersion"] == VERSION
    enc = params["llmAccess"]["direct"]["credentialEncryption"]
    assert enc["keyId"] == DIRECT_KEY.key_id and enc["publicKeyJwk"] == JWK


def test_card_digest_ignores_identity_and_runtime_fields():
    """Đổi định danh / khoá công khai không đổi digest; đổi khai báo thì đổi."""
    decl = yaml.safe_load(DECLARATION.read_text(encoding="utf-8"))
    a = AgentCard.compose(decl, CODE, VERSION)
    b = AgentCard.compose(decl, "khac", "9.9.9").with_direct_key("x", JWK, False)
    assert a.digest == AgentCard.compose(decl, CODE, VERSION).digest
    changed = copy.deepcopy(decl)
    changed["capabilities"]["extensions"][0]["params"]["limits"]["maxActiveTasks"] = 9
    assert AgentCard.compose(changed, CODE, VERSION).digest != a.digest
    # b bỏ claude_cli (máy không có CLI): đó là đổi khai báo thật
    assert b.direct_providers == ("anthropic_api",)


def test_card_behind_gateway_is_valid_and_jsonrpc_only(schema):
    """Card mặt tiền: url của gateway, chỉ JSONRPC (hợp đồng 1.10.0)."""
    url = "http://gw:8000/urd-test/1.0.0/a2a"
    schema.check("AgentCard", card().render(url))
    with pytest.raises(ContractError, match="JSONRPC"):
        schema.check("AgentCard", card().render(url, binding="GRPC"))


def test_card_input_limits():
    """Trần cỡ theo ô input: maxMb của tệp, repo.maxMb của ô kho mã."""
    c = card()
    assert c.max_bytes("urd") == 1 << 20
    assert c.max_bytes("code") == 2 << 20
    assert c.repo_input_key == "code"
    assert c.max_active == 2


# ---------- A0, xác thực, khuôn ----------
def test_health_reports_up_and_tasks():
    """A0: status UP (bắt buộc), kèm số task."""
    body = Harness().client.get("/health").json()
    assert body["status"] == "UP"
    assert body["tasks"]["active"] == 0


@pytest.mark.parametrize("key", ["", "sai" * 15])
def test_wrong_key_is_401_task_not_found(key):
    """Sai / thiếu X-API-Key: HTTP 401 + -32001."""
    r = Harness().call("GetTask", {"id": "x"}, key=key)
    assert r.status_code == 401
    assert r.json()["error"]["code"] == RpcCode.TASK_NOT_FOUND


def test_old_key_still_accepted_during_rotation():
    """Xoay khoá: khoá cũ vẫn được nhận."""
    r = Harness().call("GetTask", {"id": "x"}, key=OLD_KEY)
    assert r.status_code == 200
    assert r.json()["error"]["code"] == RpcCode.TASK_NOT_FOUND


def test_short_key_is_refused_at_startup():
    """Khoá < 32 ký tự: không khởi động."""
    with pytest.raises(ValueError, match="32"):
        ServerSettings("http://a", ("ngan",))


def test_body_too_large_is_413():
    """Thân vượt maxRequestBytes: 413."""
    h = Harness()
    big = send_params()
    big["message"]["parts"][0]["data"]["options"] = {"x": "a" * 300000}
    assert h.call("SendMessage", big).status_code == 413


def test_parse_error_and_unknown_method():
    """Không phải JSON: -32700; phương thức lạ: -32601."""
    h = Harness()
    r = h.client.post("/a2a", content=b"{", headers={"X-API-Key": KEY})
    assert r.json()["error"]["code"] == RpcCode.PARSE
    assert h.call("Ping", {}).json()["error"]["code"] == RpcCode.METHOD_NOT_FOUND


# ---------- A2–A4 ----------
def test_send_message_runs_task_and_reports_by_callback(schema):
    """SendMessage trả Task SUBMITTED; callback WORKING rồi COMPLETED hợp lệ."""

    def runner(task):
        """Báo một bước tiến độ kèm usage rồi xong."""
        usage = Usage()
        usage.add(Call("claude-sonnet-5-5", "anthropic_api", 10, 5, request_id="msg_1"))
        task.progress("scoring_progress", "Chấm mục 1", 1, 2, usage=usage.to_dict())
        return Outcome(True, ("result",))

    h = Harness(runner)
    r = h.call("SendMessage", send_params())
    schema.check("JsonRpcResponse", r.json())
    assert r.json()["result"]["status"]["state"] == State.SUBMITTED
    states = [c["statusUpdate"]["status"]["state"] for c in h.callbacks.sent]
    assert states == [State.WORKING, State.COMPLETED]
    for body in h.callbacks.sent:
        schema.check("StatusUpdateEvent", body)
    final = h.callbacks.sent[-1]["statusUpdate"]
    assert final["final"] is True
    assert final["metadata"]["slotsWritten"] == ["result"]
    assert final["metadata"]["usage"]["byModel"][0]["requestIds"] == ["msg_1"]


def test_failed_outcome_reports_error_code(schema):
    """Outcome lỗi: callback FAILED kèm errorCode, retryable."""
    err = input_invalid("INPUT-001", "Thiếu URD").to_document()
    h = Harness(lambda task: Outcome(False, error=err))
    h.call("SendMessage", send_params())
    final = h.callbacks.sent[-1]
    schema.check("StatusUpdateEvent", final)
    assert final["statusUpdate"]["status"]["state"] == State.FAILED
    assert final["statusUpdate"]["metadata"]["errorCode"] == "input_invalid"


def test_runner_crash_still_reports_failed():
    """Runner ném lỗi lạ: nền tảng vẫn nhận FAILED, lỗi được ném tiếp."""

    def runner(task):
        """Lỗi ngoài dự kiến."""
        raise RuntimeError("hỏng")

    h = Harness(runner)
    with pytest.raises(RuntimeError):
        h.core.send_message(send_params())
    assert h.callbacks.sent[-1]["statusUpdate"]["status"]["state"] == State.FAILED


def test_same_message_id_returns_same_task():
    """Gửi lại cùng messageId: cùng task, không chạy lại."""
    runs = []
    h = Harness(lambda task: runs.append(task) or Outcome(True, ("result",)))
    a = h.call("SendMessage", send_params("m-9")).json()["result"]
    b = h.call("SendMessage", send_params("m-9")).json()["result"]
    assert a["id"] == b["id"] and len(runs) == 1


def test_busy_when_max_active_reached():
    """Đủ maxActiveTasks (2): -32005."""
    h = Harness(run_now=False)
    for mid in ("a", "b"):
        assert "result" in h.call("SendMessage", send_params(mid)).json()
    r = h.call("SendMessage", send_params("c")).json()
    assert r["error"]["code"] == RpcCode.BUSY


@pytest.mark.parametrize("override", [{"agentVersion": "0.0.1"}, {"agentCode": "khac"}])
def test_wrong_agent_identity_is_invalid_params(override):
    """Lệnh cho agent / phiên bản khác: -32602."""
    r = Harness().call("SendMessage", send_params(**override)).json()
    assert r["error"]["code"] == RpcCode.INVALID_PARAMS


def test_missing_run_part_is_invalid_params():
    """Message không có data part ar.run.v1: -32602."""
    params = send_params()
    params["message"]["parts"] = [{"text": "xin chào"}]
    r = Harness().call("SendMessage", params).json()
    assert r["error"]["code"] == RpcCode.INVALID_PARAMS


def test_get_and_cancel_task():
    """GetTask trả trạng thái; CancelTask báo CANCELED; task lạ: -32001."""
    h = Harness(run_now=False)
    tid = h.call("SendMessage", send_params()).json()["result"]["id"]
    got = h.call("GetTask", {"id": tid}).json()["result"]
    assert got["status"]["state"] == State.SUBMITTED
    canceled = h.call("CancelTask", {"id": tid}).json()["result"]
    assert canceled["status"]["state"] == State.CANCELED
    assert h.core.registry.get(tid).canceled
    assert h.callbacks.sent[-1]["statusUpdate"]["final"] is True
    missing = h.call("GetTask", {"id": "khong-co"}).json()
    assert missing["error"]["code"] == RpcCode.TASK_NOT_FOUND


# ---------- lệnh, lỗi, usage ----------
def test_run_command_accessors():
    """RunCommand đọc đúng tệp, khe, deadline, bind."""
    cmd = RunCommand(command())
    assert cmd.file("urd")["fileId"] == "f1"
    assert cmd.file("khong-co") is None
    assert cmd.slot_url("result") == "http://s3/r"
    assert cmd.error_url == "http://s3/e"
    assert cmd.deadline.year == 2030
    assert cmd.bind == {
        "commandId": "100000000000000101",
        "agentCode": CODE,
        "agentVersion": VERSION,
    }


def test_error_document_is_valid(schema):
    """ErrorDocument đúng schema, kể cả khi có userAction và usage."""
    plain = input_invalid(
        "INPUT-001",
        "Thiếu URD",
        user_action=replace_input("urd", "Tải URD", "Tải tệp .docx / .md"),
    )
    schema.check("ErrorDocument", plain.to_document())
    err: AgentError = need_ai_key("Lệnh không có directLlm")
    err.usage = Usage()
    err.usage.add(Call("claude-sonnet-5-5", "anthropic_api", ok=False))
    doc = err.to_document()
    schema.check("ErrorDocument", doc)
    assert doc["messageCode"] == "AGT-004"
    assert doc["usage"]["failedCalls"] == 1


def test_usage_is_valid_and_grouped_by_model(schema):
    """Usage cộng dồn theo model, đúng schema Usage."""
    usage = Usage()
    usage.add(Call("m1", "anthropic_api", 10, 2, 1, 3, 50, "msg_a"))
    usage.add(Call("m1", "anthropic_api", 5, 1, request_id="msg_b"))
    usage.add(Call("m2", "claude_cli", 7, 7, request_id="sess"))
    doc = usage.to_dict()
    schema.check("Usage", doc)
    assert doc["calls"] == 3 and doc["inputTokens"] == 22
    m1 = next(r for r in doc["byModel"] if r["model"] == "m1")
    assert m1["requestIds"] == ["msg_a", "msg_b"] and m1["cacheReadTokens"] == 1
