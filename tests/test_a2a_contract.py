"""Agent A2A chạy thật (agent/app.py → FastAPI) với server giả đóng vai nền tảng Agent Review:
S3 (URL ký sẵn, E1 / E2), webhook (P3) và Anthropic Messages API (B5, trả tool_use để deepagents chạy script của skill).

Mọi thứ đi qua dây được kiểm theo a2a.schema.json của hợp đồng agent-a2a/v1 1.8.0 (bản chép ở agent/contract/):
lệnh SendMessage test gửi (JsonRpcRequest), trả lời JSON-RPC (JsonRpcResponse), Agent Card (AgentCard), mọi callback
(StatusUpdateEvent), khe result (ResultDocument), error.json (ErrorDocument). Không gọi mạng ngoài, không cần khoá thật.
"""

# pylint: disable=redefined-outer-name
# pylint: disable=invalid-name  # do_GET / do_PUT / do_POST là tên bắt buộc của http.server

import hashlib
import importlib.util
import io
import json
import logging
import posixpath
import random
import re
import shlex
import threading
import time
import uuid
import zipfile
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from typing import Any

import pytest
from conftest import ROOT, SKILLS
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator

from skillops import packaging
from skillops.a2a import EXT
from skillops.a2a import llm_envelope as env
from skillops.a2a.infrastructure import DirectKey
from skillops.config import AGENT_CODE
from skillops.utils import capture_logs

BUNDLE = json.loads(packaging.SCHEMA.read_text(encoding="utf-8"))
VERSION = "1.3.0"
API_KEY = "khoa-phien-ban-agent-" + "x" * 22  # 43 ký tự như khoá thật
NEXT_KEY = "khoa-sap-dung-" + "y" * 29
AI_KEY = "sk-ant-khoa-ai-khong-duoc-lo-ra-ngoai"
MODEL, MODEL_ID = "claude-sonnet-5-5", "claude-sonnet-5-5-20261201"
PUBLIC_URL = "http://agent-phan-loai-van-ban-1-3-0:8080"
# execution của cách 1 (LLM gateway), đúng $defs/Execution như ví dụ trong openapi.yaml — agent này phải từ chối
GATEWAY_EXECUTION = {
    "gatewayUrl": "http://ar-llm-gateway:9311",
    "runToken": "rt_" + "x" * 40,
    "providerType": "anthropic_api",
    "wire": "vnpt_llm_v1",
    "dataBoundary": "external_masked",
    "models": {"default": "claude-sonnet-5-5"},
    "provider": {
        "connectionId": "C1",
        "providerType": "anthropic_api",
        "model": "claude-sonnet-5-5",
        "keySource": "personal",
        "region": "external_masked",
    },
}
# giá cực cao để thử trần chi phí: 1 lần gọi (100 token vào) ≈ 0.1 USD
PRICES = {MODEL: {"input": 1000, "output": 1000, "cacheRead": 1000, "cacheWrite": 1000}}


def check(defn: str, obj) -> None:
    Draft202012Validator({**BUNDLE, "$ref": f"#/$defs/{defn}"}).validate(obj)


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(d: datetime) -> str:
    return d.isoformat(timespec="seconds").replace("+00:00", "Z")


def _docx(paragraphs: list[str]) -> bytes:
    w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    body = "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragraphs)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("word/document.xml", f'<w:document xmlns:w="{w}"><w:body>{body}</w:body></w:document>')
    return buf.getvalue()


# ── server giả của nền tảng: S3 + webhook + Anthropic ───────────────────────────────────────────────────────────────
class Platform:
    def __init__(self):
        self.objects: dict[str, bytes] = {}
        self.puts: dict[str, tuple[bytes, str, float]] = {}
        self.events: dict[str, list[tuple[dict, float]]] = {}
        self.ai_requests: list[tuple[dict, dict]] = []
        self.ai_mode = "ok"
        self.ai_delay = 0.0
        self.lock = threading.Lock()
        self._n = 0
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def reset(self):
        with self.lock:
            self.ai_mode, self.ai_delay = "ok", 0.0

    def ai_count(self) -> int:
        return len(self.ai_requests)

    # ---------- Anthropic giả: đọc SKILL.md → chạy script → trả JSON ----------
    def anthropic(self, headers: dict, body: dict) -> tuple[int, dict[str, str], dict[str, Any]]:
        with self.lock:
            self.ai_requests.append((headers, body))
            self._n += 1
            n, mode = self._n, self.ai_mode
        if self.ai_delay:
            time.sleep(self.ai_delay)
        if mode == "auth":
            return 401, {}, {"type": "error", "error": {"type": "authentication_error", "message": "invalid x-api-key"}}
        if mode in ("down", "flaky"):  # flaky: chỉ lần gọi đầu quá tải, sau đó bình thường
            if mode == "flaky":
                with self.lock:
                    self.ai_mode = "ok"
            return 529, {"retry-after": "0"}, {"type": "error", "error": {"type": "overloaded_error", "message": "x"}}
        msgs = body["messages"]
        first = msgs[0]["content"]
        user_text = (
            first if isinstance(first, str) else "".join(b.get("text", "") for b in first if b.get("type") == "text")
        )
        last = msgs[-1]
        content: list[dict[str, Any]]
        results = (
            [b for b in last["content"] if b.get("type") == "tool_result"] if isinstance(last["content"], list) else []
        )
        if results and results[-1]["tool_use_id"].startswith("toolu_exec"):
            raw = results[-1]["content"]
            raw = raw if isinstance(raw, str) else "".join(b.get("text", "") for b in raw)
            match = re.search(r"\{.*\}", raw, re.S)
            content, stop = [{"type": "text", "text": match.group(0) if match else raw}], "end_turn"
        elif results and results[-1]["tool_use_id"].startswith("toolu_read"):
            path = next(
                b["input"]["file_path"]
                for m in msgs
                if m["role"] == "assistant" and isinstance(m["content"], list)
                for b in m["content"]
                if b.get("type") == "tool_use" and b["id"].startswith("toolu_read")
            )
            command = f"python {posixpath.dirname(path)}/scripts/phan_loai.py --text {shlex.quote(user_text)}"
            content = [{"type": "tool_use", "id": f"toolu_exec_{n}", "name": "execute", "input": {"command": command}}]
            stop = "tool_use"
        else:
            system = body.get("system")
            system = system if isinstance(system, str) else " ".join(b.get("text", "") for b in system or [])
            found = re.search(r"(/skills/[\w\-/]+/SKILL\.md)", system)
            assert found, "system prompt của deepagents không có đường dẫn SKILL.md"
            path = found.group(1)
            content = [{"type": "tool_use", "id": f"toolu_read_{n}", "name": "read_file", "input": {"file_path": path}}]
            stop = "tool_use"
        usage = {
            "input_tokens": 100,
            "output_tokens": 20,
            "cache_read_input_tokens": 10,
            "cache_creation_input_tokens": 0,
        }
        return (
            200,
            {},
            {
                "id": f"msg_{n:04d}",
                "type": "message",
                "role": "assistant",
                "model": MODEL_ID,
                "content": content,
                "stop_reason": stop,
                "stop_sequence": None,
                "usage": usage,
            },
        )

    def _handler(self):
        platform = self

        class Handler(BaseHTTPRequestHandler):  # pylint: disable=invalid-name  # do_GET… là tên của http.server
            def log_message(self, *args):  # noqa: D401  # im lặng
                pass

            def _reply(self, status: int, body: bytes = b"", headers: dict | None = None):
                self.send_response(status)
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _body(self) -> bytes:
                return self.rfile.read(int(self.headers.get("content-length") or 0))

            def do_GET(self):  # noqa: N802
                name = self.path.removeprefix("/s3/in/")
                if name.startswith("expired") or name not in platform.objects:
                    self._reply(403)
                else:
                    self._reply(200, platform.objects[name])

            def do_PUT(self):  # noqa: N802
                with platform.lock:
                    platform.puts[self.path.removeprefix("/s3/out/")] = (
                        self._body(),
                        self.headers.get("content-type", ""),
                        time.monotonic(),
                    )
                self._reply(200)

            def do_POST(self):  # noqa: N802
                body = self._body()
                if self.path == "/v1/messages":
                    lowered = {k.lower(): v for k, v in self.headers.items()}
                    status, headers, data = platform.anthropic(lowered, json.loads(body))
                    self._reply(status, json.dumps(data).encode(), {"content-type": "application/json", **headers})
                    return
                token = self.path.removeprefix("/hook/")
                if self.headers.get("authorization") != f"Bearer {token}":
                    self._reply(401)
                    return
                assert self.headers.get("content-type") == "application/a2a+json"
                with platform.lock:
                    platform.events.setdefault(token, []).append((json.loads(body), time.monotonic()))
                self._reply(200)

        return Handler


# ── fixtures: build agent/build tạm, dựng app từ agent/app.py ───────────────────────────────────────────────────────
@pytest.fixture(scope="module")
def platform():
    p = Platform()
    yield p
    p.server.shutdown()


@pytest.fixture(scope="module")
def agent(tmp_path_factory, platform):
    build = tmp_path_factory.mktemp("build")
    card = packaging.render_card(
        packaging.load_template(), agent_version=VERSION, changelog="test", eval_config="skills:/phan-loai-van-ban/3"
    )
    lock = {
        "name": "phan-loai-van-ban",
        "registryVersion": 3,
        "skillVersion": "3",
        "digest": "d" * 64,
        "agentCode": AGENT_CODE,
        "agentVersion": VERSION,
    }
    packaging.write_bundle(SKILLS["v3"], lock, card, build)
    priv, pub = env.generate_keypair(3072)
    key = DirectKey(priv)
    with pytest.MonkeyPatch.context() as mp:
        for k, v in {
            "AGENT_BUILD_DIR": str(build),
            "AGENT_NO_AUTOBUILD": "1",
            "AR_API_KEY": API_KEY,
            "AR_API_KEY_NEXT": NEXT_KEY,
            "AGENT_PUBLIC_URL": PUBLIC_URL,
            "AI_PRICES_JSON": json.dumps(PRICES),
            "AI_MAX_OUTPUT_TOKENS": "8192",
        }.items():
            mp.setenv(k, v)
        spec = importlib.util.spec_from_file_location("agent_app_under_test", ROOT / "agent" / "app.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        app = module.build(key)
        yield SimpleNamespace(client=TestClient(app), key=key, pub=pub, platform=platform)


@pytest.fixture(autouse=True)
def _reset(platform):
    platform.reset()


# ── dựng lệnh ar.run.v1 như nền tảng ────────────────────────────────────────────────────────────────────────────────
def command(  # pylint: disable=too-many-arguments,too-many-locals
    ag,
    *,
    files=(),
    options=None,
    direct=True,
    execution=None,
    limits=None,
    payload=None,
    model=MODEL,
    allow=(MODEL,),
    fmt="md",
    sha_ok=True,
):
    p = ag.platform
    cmd_id = str(random.randint(10**18, 10**19 - 1))
    deadline = _now() + timedelta(hours=1)
    inputs = []
    if files:
        refs = []
        for n, data in enumerate(files, 1):
            name = data if isinstance(data, str) else f"{cmd_id}-{n}"
            if not isinstance(data, str):
                p.objects[name] = data
            body = p.objects.get(name, b"")
            sha = hashlib.sha256(body).hexdigest() if sha_ok else "0" * 64
            refs.append(
                {
                    "fileId": f"F{n}",
                    "format": fmt,
                    "ref": {"url": f"{p.url}/s3/in/{name}", "sha256": sha, "sizeBytes": len(body)},
                }
            )
        inputs = [{"key": "van-ban", "files": refs}]

    def slot(name, bucket):
        return {
            "name": name,
            "url": f"{p.url}/s3/out/{cmd_id}/{name}",
            "object": {"bucket": bucket, "key": f"T1/{cmd_id}/{name}"},
            "maxBytes": 4194304 if name == "result" else 1048576,
        }

    run = {
        "schema": "ar.run.v1",
        "operation": "run",
        "agentCode": AGENT_CODE,
        "agentVersion": VERSION,
        "correlation": {
            "jobId": "T26121000001",
            "commandId": cmd_id,
            "attempt": 1,
            "mode": "review",
            "waybillNo": "J-20261210-00001",
            "jobType": "PLVB_CLASSIFY",
        },
        "limits": {"deadline": _iso(deadline), **(limits or {})},
        "inputs": inputs,
        "knowledge": [],
        "options": options or {},
        "output": {
            "expiresAt": _iso(deadline),
            "slots": [
                slot("result", "ar-exchange"),
                {**slot("artifact-1", "ar-artifacts"), "mediaType": "text/markdown"},
            ],
        },
        "errorOutput": {"url": f"{p.url}/s3/out/{cmd_id}/error.json", "maxBytes": 65536},
    }
    if direct:
        plain = {
            "apiKey": AI_KEY,
            "commandId": cmd_id,
            "agentCode": AGENT_CODE,
            "agentVersion": VERSION,
            "exp": _iso(deadline),
            **(payload or {}),
        }
        run["directLlm"] = {
            "providerType": "anthropic_api",
            "model": model,
            "baseUrl": p.url,
            "dataBoundary": "external_masked",
            "modelAllowlist": list(allow),
            "maxOutputTokens": 4096,
            "connectionId": "C1",
            "credential": env.seal(json.dumps(plain).encode(), ag.pub, ag.key.key_id),
        }
    if execution:
        run["execution"] = execution
    return run


def rpc(ag, method, params, *, key=API_KEY, rid=None):
    body = {"jsonrpc": "2.0", "id": rid or str(uuid.uuid4()), "method": method, "params": params}
    check("JsonRpcRequest", body)  # lệnh của test đúng hợp đồng
    return ag.client.post("/a2a", json=body, headers={"X-API-Key": key, "A2A-Version": "1.0", "A2A-Extensions": EXT})


def send(ag, run, message_id=None):
    """SendMessage như nền tảng → (response json, token webhook, commandId)."""
    token = uuid.uuid4().hex
    mid = message_id or f"{run['correlation']['commandId']}-1"
    params = {
        "message": {"messageId": mid, "role": "ROLE_USER", "parts": [{"mediaType": "application/json", "data": run}]},
        "configuration": {
            "blocking": False,
            "pushNotificationConfig": {
                "url": f"{ag.platform.url}/hook/{token}",
                "token": token,
                "authentication": {"scheme": "Bearer", "credentials": token},
            },
        },
    }
    r = rpc(ag, "SendMessage", params, rid=mid)
    assert r.status_code == 200
    check("JsonRpcResponse", r.json())
    return r.json(), token, run["correlation"]["commandId"]


def wait_final(ag, token, timeout=60) -> list[dict]:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        events = [e for e, _ in ag.platform.events.get(token, [])]
        if any(e["statusUpdate"]["final"] for e in events):
            for e in events:
                check("StatusUpdateEvent", e)
            return events
        time.sleep(0.05)
    raise AssertionError("không nhận được callback final")


def final_state(events) -> str:
    return next(e["statusUpdate"]["status"]["state"] for e in events if e["statusUpdate"]["final"])


def result_of(ag, cmd_id) -> dict:
    doc = json.loads(ag.platform.puts[f"{cmd_id}/result"][0])
    check("ResultDocument", doc)
    return doc


def error_of(ag, cmd_id) -> dict:
    err = json.loads(ag.platform.puts[f"{cmd_id}/error.json"][0])
    check("ErrorDocument", err)
    return err


# ── A1, A0, xác thực ────────────────────────────────────────────────────────────────────────────────────────────────
def test_a1_agent_card(agent):
    r = agent.client.get("/.well-known/agent-card.json")
    assert r.status_code == 200
    card = r.json()
    check("AgentCard", card)
    assert card["supportedInterfaces"][0]["url"] == f"{PUBLIC_URL}/a2a"
    params = card["capabilities"]["extensions"][0]["params"]
    assert params["agentCode"] == AGENT_CODE and params["agentVersion"] == card["version"] == VERSION
    assert params["llmAccess"]["modes"] == ["direct"] and "wires" not in params  # không dùng LLM gateway
    enc = params["llmAccess"]["direct"]["credentialEncryption"]
    assert enc["keyId"] == agent.key.key_id and len(enc["publicKeyJwk"]["n"]) >= 500
    assert "d" not in enc["publicKeyJwk"] and "p" not in enc["publicKeyJwk"]  # chỉ khoá công khai


def test_a0_health(agent):
    r = agent.client.get("/health")
    assert r.status_code == 200 and r.json() == {"status": "UP"}


@pytest.mark.parametrize("key, status", [(API_KEY, 200), (NEXT_KEY, 200), ("sai", 401), ("", 401)])
def test_a3_key_probe(agent, key, status):
    r = rpc(agent, "GetTask", {"id": str(uuid.uuid4())}, key=key)
    assert r.status_code == status
    assert r.json()["error"]["code"] == -32001  # 200 + -32001 = khoá đúng; 401 = khoá sai


def test_a2_body_too_large(agent):
    big = {"jsonrpc": "2.0", "id": "x", "method": "GetTask", "params": {"id": "a" * 300_000}}
    r = agent.client.post("/a2a", json=big, headers={"X-API-Key": API_KEY})
    assert r.status_code == 413


def test_a2_wrong_agent_version(agent):
    run = command(agent, options={"trich-yeu": "Báo cáo sự cố mạng"})
    run["agentVersion"] = "9.9.9"
    out, _, _ = send(agent, run)
    assert out["error"]["code"] == -32602


# ── A2 chạy trọn: SendMessage → P3 WORKING (+usage) → E2 result / artifact → P3 COMPLETED ───────────────────────────
def test_full_run(agent, tmp_path):  # pylint: disable=too-many-locals  # một lượt trọn, kiểm mọi API trên đường đi
    p = agent.platform
    n0 = p.ai_count()
    files = [
        "# Tờ trình\nĐề nghị thanh toán kinh phí hội thảo, liên hệ ke.toan@vnpt.vn, 0912 345 678".encode(),
        _docx(["Báo cáo sự cố phần mềm eOffice", "Người báo: 0987654321"]),
    ]
    run = command(agent, files=files, fmt="zip", options={"trich-yeu": "Mời họp giao ban tuần"})  # md gửi nhãn zip
    root = logging.getLogger()
    old = root.level
    root.setLevel(logging.DEBUG)
    try:
        with capture_logs(tmp_path / "agent.log") as log_path:
            out, token, cmd_id = send(agent, run)
            assert out["result"]["status"]["state"] == "TASK_STATE_SUBMITTED" and out["result"]["kind"] == "task"
            events = wait_final(agent, token)
    finally:
        root.setLevel(old)

    assert final_state(events) == "TASK_STATE_COMPLETED"
    final = events[-1]["statusUpdate"]
    assert final["metadata"]["slotsWritten"] == ["result", "artifact-1"]
    working = [e["statusUpdate"] for e in events if e["statusUpdate"]["status"]["state"] == "TASK_STATE_WORKING"]
    milestones = [w["metadata"]["progress"]["milestone"] for w in working]
    assert milestones[:3] == ["read_started", "read_completed", "scoring_started"]
    with_usage = [w["metadata"]["usage"] for w in working if "usage" in w.get("metadata", {})]
    assert len(with_usage) >= 3  # direct: usage cộng dồn sau mỗi bước có gọi LLM
    assert [u["calls"] for u in with_usage] == sorted(u["calls"] for u in with_usage)  # không giảm

    # E2 trước P3 final
    final_at = p.events[token][-1][1]
    assert p.puts[f"{cmd_id}/result"][2] < final_at and p.puts[f"{cmd_id}/artifact-1"][2] < final_at
    assert p.puts[f"{cmd_id}/artifact-1"][1] == "text/markdown"

    doc = result_of(agent, cmd_id)
    assert doc["commandId"] == cmd_id and doc["mode"] == "review"
    verdicts = {i["criterionCode"]: i["verdict"] for i in doc["items"]}
    assert verdicts == {"PLVB-01": "needs_human", "PLVB-02": "pass", "PLVB-03": "pass"}  # trích yếu: đơn vị mặc định
    assert "Phòng Tài chính - Kế toán" in doc["items"][1]["reason"]
    assert "Phòng Kỹ thuật - CNTT" in doc["items"][2]["reason"]

    usage = doc["usage"]
    calls = p.ai_requests[n0:]
    assert usage["calls"] == len(calls) == 9 and usage["failedCalls"] == 0  # 3 văn bản × 3 lời gọi
    assert usage["inputTokens"] == 900 and usage["cacheReadTokens"] == 90  # đúng số API trả, không cộng cache
    row = usage["byModel"][0]
    assert row["via"] == "direct" and row["providerType"] == "anthropic_api" and row["model"] == MODEL_ID
    assert row["requestIds"] == [f"msg_{n:04d}" for n in range(n0 + 1, n0 + 10)]

    for headers, body in calls:  # B5: đúng khoá của kết nối AI, đúng model, không vượt trần, đã che
        # SDK anthropic ≥ 2.x gửi khoá qua Authorization: Bearer; bản cũ qua x-api-key
        assert headers.get("x-api-key", headers.get("authorization", "").removeprefix("Bearer ")) == AI_KEY
        assert body["model"] == MODEL and body["max_tokens"] <= 4096 and not body.get("stream")
        sent = json.dumps(body, ensure_ascii=False)
        assert "@vnpt.vn" not in sent and "0912 345 678" not in sent and "0987654321" not in sent
    report = p.puts[f"{cmd_id}/artifact-1"][0].decode()
    assert "Phân loại văn bản đến" in report and "@vnpt.vn" not in report

    logged = log_path.read_text(encoding="utf-8")
    assert "run.done" in logged  # đối chứng: log của lượt có được ghi
    for secret in (AI_KEY, API_KEY, token, "/s3/in/", "/s3/out/", "eOffice", "hội thảo"):
        assert secret not in logged, f"log lộ: {secret}"


def test_a2_idempotent(agent):
    p = agent.platform
    run = command(agent, options={"trich-yeu": "Báo cáo sự cố máy chủ"})
    n0 = p.ai_count()
    first, token, cmd_id = send(agent, run)
    again, _, _ = send(agent, run, message_id=f"{cmd_id}-1")
    assert again["result"]["id"] == first["result"]["id"]
    assert final_state(wait_final(agent, token)) == "TASK_STATE_COMPLETED"
    assert p.ai_count() - n0 == 3  # chạy đúng một lần


def test_a2_busy_then_a4_cancel(agent):
    p = agent.platform
    p.ai_delay = 0.5
    runs = [command(agent, options={"trich-yeu": f"Báo cáo sự cố hệ thống {n}"}) for n in range(3)]
    (a, ta, _), (b, tb, _) = send(agent, runs[0]), send(agent, runs[1])
    busy, _, _ = send(agent, runs[2])
    assert busy["error"]["code"] == -32005  # maxActiveTasks = 2 → bận, không phải lỗi

    r = rpc(agent, "CancelTask", {"id": a["result"]["id"]})
    check("JsonRpcResponse", r.json())
    assert r.json()["result"]["status"]["state"] == "TASK_STATE_CANCELED"
    assert final_state(wait_final(agent, ta)) == "TASK_STATE_CANCELED"
    assert final_state(wait_final(agent, tb)) == "TASK_STATE_COMPLETED"
    time.sleep(2)  # luồng của task đã huỷ chạy nốt lời gọi dở rồi dừng
    states = [e["statusUpdate"]["status"]["state"] for e, _ in p.events[ta]]
    assert "TASK_STATE_COMPLETED" not in states  # không có kết thúc thứ hai sau CANCELED
    r = rpc(agent, "GetTask", {"id": b["result"]["id"]})
    assert r.json()["result"]["status"]["state"] == "TASK_STATE_COMPLETED"


# ── B5: lệnh không dùng được kết nối AI → error.json + FAILED, không gọi AI ──────────────────────────────────────────
@pytest.mark.parametrize(
    "kwargs, error_code, message_code",
    [
        # lệnh cách 1 (gateway, chỉ execution — schema cấm có cả execution lẫn directLlm) → agent chỉ direct từ chối
        ({"execution": GATEWAY_EXECUTION, "direct": False}, "invalid_command", "TASK-400"),
        ({"direct": False}, "invalid_command", "AGT-004"),
        ({"payload": {"commandId": "1234567890123456789"}}, "invalid_command", "TASK-400"),
        ({"payload": {"exp": "2020-01-01T00:00:00Z"}}, "invalid_command", "TASK-400"),
        ({"payload": {"agentVersion": "1.2.0"}}, "invalid_command", "TASK-400"),
        ({"model": "claude-opus-5-5"}, "invalid_command", "TASK-400"),
    ],
)
def test_b5_rejects_unusable_ai_connection(agent, kwargs, error_code, message_code):
    p = agent.platform
    n0 = p.ai_count()
    run = command(agent, options={"trich-yeu": "Báo cáo sự cố mạng"}, **kwargs)
    _, token, cmd_id = send(agent, run)
    assert final_state(wait_final(agent, token)) == "TASK_STATE_FAILED"
    err = error_of(agent, cmd_id)
    assert (err["errorCode"], err["messageCode"]) == (error_code, message_code)
    if message_code == "AGT-004":
        assert err["userAction"]["title"] == "Chọn kết nối AI có khoá API"
    assert "usage" not in err and p.ai_count() == n0
    assert AI_KEY not in json.dumps(err)


def test_b5_provider_rejects_key(agent):
    agent.platform.ai_mode = "auth"
    _, token, cmd_id = send(agent, command(agent, options={"trich-yeu": "Báo cáo sự cố mạng"}))
    assert final_state(wait_final(agent, token)) == "TASK_STATE_FAILED"
    err = error_of(agent, cmd_id)
    assert err["errorCode"] == "provider_not_allowed" and err["retryable"] is False
    assert err["usage"]["failedCalls"] == 1 and err["usage"]["byModel"][0]["requestIds"] == []


def test_b5_transient_error_is_retried(agent):
    agent.platform.ai_mode = "flaky"  # lần gọi đầu 529 + retry-after: 0
    _, token, cmd_id = send(agent, command(agent, options={"trich-yeu": "Báo cáo sự cố mạng"}))
    assert final_state(wait_final(agent, token)) == "TASK_STATE_COMPLETED"
    usage = result_of(agent, cmd_id)["usage"]
    assert usage["failedCalls"] == 1 and usage["calls"] == 3


def test_b5_provider_down(agent):
    agent.platform.ai_mode = "down"
    _, token, cmd_id = send(agent, command(agent, options={"trich-yeu": "Báo cáo sự cố mạng"}))
    assert final_state(wait_final(agent, token)) == "TASK_STATE_FAILED"
    err = error_of(agent, cmd_id)
    assert err["errorCode"] == "provider_unavailable" and err["retryable"] is True
    assert err["usage"]["failedCalls"] == 3  # 1 lần + 2 lần thử lại, đều được báo


def test_b5_cost_cap_and_deadline(agent):
    p = agent.platform
    files = ["Báo cáo sự cố mạng".encode(), "Đề nghị tạm ứng chi phí".encode()]
    _, token, cmd_id = send(agent, command(agent, files=files, limits={"costCapUsd": 0.05}))
    assert final_state(wait_final(agent, token)) == "TASK_STATE_COMPLETED"
    assert [i["verdict"] for i in result_of(agent, cmd_id)["items"]] == ["pass", "not_evaluated"]

    n0 = p.ai_count()
    run = command(agent, files=files)
    run["limits"]["deadline"] = _iso(_now() + timedelta(seconds=30))  # còn < 60 s
    _, token, cmd_id = send(agent, run)
    assert final_state(wait_final(agent, token)) == "TASK_STATE_COMPLETED"
    assert {i["verdict"] for i in result_of(agent, cmd_id)["items"]} == {"not_evaluated"}
    assert p.ai_count() == n0


# ── E1, dữ liệu ─────────────────────────────────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize(
    "kwargs, message_code, retryable",
    [
        ({"files": ["Báo cáo sự cố".encode()], "sha_ok": False}, "INPUT-002", False),
        ({"files": ["expired-url"]}, "INPUT-003", True),
    ],
)
def test_e1_input_checks(agent, kwargs, message_code, retryable):
    n0 = agent.platform.ai_count()
    _, token, cmd_id = send(agent, command(agent, **kwargs))
    assert final_state(wait_final(agent, token)) == "TASK_STATE_FAILED"
    err = error_of(agent, cmd_id)
    assert (err["errorCode"], err["messageCode"], err["retryable"]) == ("input_invalid", message_code, retryable)
    assert agent.platform.ai_count() == n0


def test_secret_document_is_never_sent_to_ai(agent):
    n0 = agent.platform.ai_count()
    _, token, cmd_id = send(agent, command(agent, files=["TUYỆT MẬT\nV/v sự cố hệ thống".encode()]))
    assert final_state(wait_final(agent, token)) == "TASK_STATE_FAILED"
    err = error_of(agent, cmd_id)
    assert err["errorCode"] == "secret_document" and err["deleteOriginal"] is True
    assert agent.platform.ai_count() == n0


def test_missing_inputs_is_not_reviewed(agent):
    n0 = agent.platform.ai_count()
    _, token, cmd_id = send(agent, command(agent))
    assert final_state(wait_final(agent, token)) == "TASK_STATE_COMPLETED"
    doc = result_of(agent, cmd_id)
    assert [i["verdict"] for i in doc["items"]] == ["not_reviewed"]
    assert doc["items"][0]["missingInputs"][0]["inputKey"] == "van-ban"
    assert doc["usage"]["calls"] == 0 and agent.platform.ai_count() == n0
