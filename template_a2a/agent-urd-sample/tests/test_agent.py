"""Chạy agent thật qua HTTP: server giả đóng vai S3 (URL ký sẵn) + webhook của nền tảng; kiểm theo hợp đồng A2A (agent-review/nguon/hop-dong/agent-a2a/v1)."""

from __future__ import annotations

import hashlib
import io
import json
import os
import socket
import sys
import tarfile
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

import httpx
import pytest
import uvicorn
from jsonschema import Draft202012Validator

CONTRACT = Path(
    os.environ.get(
        "AR_CONTRACT_DIR",
        Path(__file__).resolve().parents[2]
        / "agent-review/nguon/hop-dong/agent-a2a/v1",
    )
)
BUNDLE = json.loads((CONTRACT / "a2a.schema.json").read_text())
RUN_TOKEN = "r" * 43
KEY = "khoa-thu-32-ky-tu-xxxxxxxxxxxxxxxx"
os.environ["AR_API_KEY"] = KEY
DIRECT_API_KEY = "sk-ant-thu-khong-duoc-lo-ra-ngoai"
_PRIV, _PUB = __import__("urd_agent.llm_envelope", fromlist=["x"]).generate_keypair(
    3072
)
_KEYFILE = Path(tempfile.mkdtemp(prefix="urd-key-")) / "agent-llm.pem"
_KEYFILE.write_bytes(_PRIV)
os.environ["AGENT_LLM_PRIVATE_KEY_FILE"] = str(
    _KEYFILE
)  # bật chế độ directLlm (khoá bí mật của agent)
# Claude CLI giả (1.4.0 direct claude_cli): ghi lại argv / token nhận được, trả JSON như `claude -p --output-format json`
_CLI_DIR = Path(tempfile.mkdtemp(prefix="urd-cli-"))
_CLI_LOG = _CLI_DIR / "calls.jsonl"
_CLI = _CLI_DIR / "claude"
_CLI.write_text(f"""#!{sys.executable}
import json, os, sys
prompt = sys.stdin.read()
with open({str(_CLI_LOG)!r}, "a") as f:
    f.write(json.dumps({{"argv": sys.argv[1:], "oauth": os.environ.get("CLAUDE_CODE_OAUTH_TOKEN"),
                        "apikey": os.environ.get("ANTHROPIC_API_KEY"), "prompt": prompt}}) + "\\n")
print(json.dumps({{"type": "result", "is_error": False, "session_id": "cli-sess-1", "result": "",
                  "structured_output": {{"items": []}},
                  "usage": {{"input_tokens": 7, "output_tokens": 300, "cache_read_input_tokens": 0,
                            "cache_creation_input_tokens": 5000}},
                  "modelUsage": {{"claude-sonnet-5-5": {{}}}}, "total_cost_usd": 0.02}}))
""")
_CLI.chmod(0o755)
os.environ["AGENT_CLAUDE_CLI"] = str(_CLI)
CLI_OWN_TOKEN = "sk-ant-oat-cua-agent-khong-duoc-lo"
os.environ["CLAUDE_CODE_OAUTH_TOKEN"] = (
    CLI_OWN_TOKEN  # đăng nhập riêng trong môi trường: agent không được dùng
)

import app as agent


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Fake(BaseHTTPRequestHandler):
    objects: ClassVar[dict[str, bytes]] = {}
    hooks: ClassVar[list[dict]] = []
    prompts: ClassVar[list[str]] = []
    too_long = False
    key_rejected = False

    def log_message(self, *a): ...

    def do_GET(self):
        data = self.objects.get(self.path)
        self.send_response(200 if data is not None else 404)
        self.end_headers()
        self.wfile.write(data or b"")

    def do_PUT(self):
        self.objects[self.path] = self.rfile.read(int(self.headers["Content-Length"]))
        self.send_response(200)
        self.end_headers()

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path in (
            "/gw/api/v1/messages",
            "/direct/v1/messages",
        ):  # gateway giả (llm-gateway/v1) / nhà cung cấp giả (direct)
            return self.llm(body)
        assert self.headers["Authorization"] == "Bearer tok-1"
        check("StatusUpdateEvent", body)
        self.hooks.append(body)
        self.send_response(200)
        self.end_headers()

    def llm(self, body):
        """Gateway giả (llm-gateway/v1, ApiResponse VNPT) hoặc nhà cung cấp giả (Anthropic Messages, direct): kiểm luật,
        rồi trả lời như một model (toàn văn: mọi tiêu chí; theo mục: một tiêu chí)."""
        direct = self.path.startswith("/direct/")
        if direct:  # gọi thẳng nhà cung cấp: khoá đã mở từ phong bì
            assert (
                self.headers["x-api-key"] == DIRECT_API_KEY
                and "Authorization" not in self.headers
            )
            assert (
                body["output_config"]["format"]["type"] == "json_schema"
                and body["max_tokens"] == 8192
            )
            user, schema = (
                body["messages"][0]["content"],
                body["output_config"]["format"]["schema"],
            )
        else:
            assert (
                self.headers["Authorization"] == f"Bearer {RUN_TOKEN}"
                and "anthropic-version" not in self.headers
            )
            assert set(body) <= {
                "model",
                "maxTokens",
                "system",
                "messages",
                "outputSchema",
                "temperature",
                "stream",
            }
            assert body["maxTokens"] == 8192 and isinstance(body["system"], str)
            user, schema = (
                body["messages"][0]["content"][0]["text"],
                body["outputSchema"],
            )
        assert not body.get("stream") and "tools" not in body
        self.prompts.append(user)
        if self.key_rejected:  # llm-gateway 1.2.0: khoá của kết nối bị từ chối
            return self.reply(
                502,
                self.api(502, "LLMGW-471", "Nhà cung cấp AI từ chối khoá của kết nối"),
            )
        crit = [
            ln[2:].split(" | ")[:2]
            for ln in user.split("<tieu_chi>\n")[1]
            .split("\n</tieu_chi>")[0]
            .splitlines()
        ]
        doc = user.split("<tai_lieu>\n")[1].split("\n</tai_lieu>")[0].splitlines()
        if "items" in schema["properties"]:
            if self.too_long:
                return self.reply(
                    400,
                    (
                        {
                            "type": "error",
                            "error": {
                                "type": "invalid_request_error",
                                "message": "prompt is too long: 250000 tokens",
                            },
                        }
                        if direct
                        else self.api(
                            400, "LLMGW-400", "Prompt quá dài so với ngữ cảnh của model"
                        )
                    ),
                )
            answer = {"items": [self.judge(code, title, doc) for code, title in crit]}
        else:
            _code, title = crit[0]
            answer = (
                {
                    "meets": "no",
                    "reason": "Chưa nêu phần ngoài phạm vi",
                    "quote": doc[0],
                    "suggestion": "Bổ sung danh sách ngoài phạm vi",
                }
                if title == "Phạm vi"
                else {
                    "meets": "yes",
                    "reason": "Nội dung phù hợp",
                    "quote": doc[0],
                    "suggestion": "",
                }
            )
        text = json.dumps(answer, ensure_ascii=False)
        if not direct:  # gateway: ApiResponse<MessageResult>
            return self.reply(
                200,
                self.api(
                    200,
                    "API-00000",
                    "Thành công",
                    {
                        "id": "msg_1",
                        "model": body["model"],
                        "stopReason": "end_turn",
                        "content": [{"type": "text", "text": text}],
                        "usage": {"inputTokens": 100, "outputTokens": 20},
                    },
                ),
            )
        usage = {
            "input_tokens": 100,
            "output_tokens": 20,  # số thật của API: có cache, model id đầy đủ
            "cache_creation_input_tokens": 300,
            "cache_read_input_tokens": 50,
        }
        self.reply(
            200,
            {
                "id": "msg_1",
                "type": "message",
                "stop_reason": "end_turn",
                "model": f"{body['model']}-20261201",
                "content": [{"type": "text", "text": text}],
                "usage": usage,
            },
        )

    @staticmethod
    def api(code, message_code, message, data=None):
        """ApiResponse<T> chuẩn VNPT của gateway."""
        out = {
            "statusCode": code,
            "messageCode": message_code,
            "message": message,
            "status": "OK" if code == 200 else "BAD_REQUEST",
            "transactionId": "7281946283741925",
        }
        return out | ({"data": data} if data is not None else {})

    @staticmethod
    def judge(code, title, doc):
        heading = next(
            (i for i, ln in enumerate(doc) if title.lower() in ln.lower()), None
        )
        if title == "Phạm vi":
            return {
                "code": code,
                "meets": "no",
                "reason": "Chưa nêu phần ngoài phạm vi",
                "quote": doc[heading + 1],
                "suggestion": "Bổ sung danh sách ngoài phạm vi",
            }
        if heading is not None:
            nxt = doc[heading + 1] if heading + 1 < len(doc) else ""
            if nxt and not nxt[:1].isdigit():
                return {
                    "code": code,
                    "meets": "yes",
                    "reason": "Đủ nội dung",
                    "quote": nxt,
                    "suggestion": "",
                }
            return {
                "code": code,
                "meets": "no",
                "reason": "Mục trống",
                "quote": doc[heading],
                "suggestion": f"Viết nội dung {title}",
            }
        word = title.split()[0].lower()
        hit = next(
            (ln for ln in doc if word in ln.lower() and not ln[:1].isdigit()), ""
        )
        return {
            "code": code,
            "meets": "yes" if hit else "no",
            "reason": "Có nội dung ở mục khác" if hit else "Thiếu mục",
            "quote": hit,
            "suggestion": "" if hit else f"Bổ sung mục {title}",
        }

    def reply(self, status, obj):
        out = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


def gateway_card():
    """Card kiểu 0.5.0 (gateway + direct) để giữ kiểm thử đường gateway của cùng bộ mã;
    card thật của phiên bản này (0.6.0) chỉ khai direct — xem env_direct."""
    from urd_agent.a2a import EXT, AgentCard

    raw = json.loads(json.dumps(agent.CARD.raw))
    params = next(e for e in raw["capabilities"]["extensions"] if e["uri"] == EXT)[
        "params"
    ]
    params["wires"] = ["vnpt_llm_v1"]
    params["llmAccess"]["modes"] = ["gateway", "direct"]
    return AgentCard(raw)


def serve(app_) -> tuple[uvicorn.Server, str]:
    ap = free_port()
    srv = uvicorn.Server(
        uvicorn.Config(app_, host="127.0.0.1", port=ap, log_level="warning")
    )
    threading.Thread(target=srv.run, daemon=True).start()
    for _ in range(50):
        try:
            httpx.get(f"http://127.0.0.1:{ap}/health")
            break
        except httpx.HTTPError:
            time.sleep(0.1)
    return srv, f"http://127.0.0.1:{ap}"


@pytest.fixture(scope="module")
def env_direct(env):
    """Agent đúng card 0.6.0: modes [direct] — không dùng LLM gateway."""
    srv, api = serve(agent.app)
    yield env[0], api
    srv.should_exit = True


@pytest.fixture(scope="module")
def env():
    fp, ap = free_port(), free_port()
    fake = ThreadingHTTPServer(("127.0.0.1", fp), Fake)
    threading.Thread(target=fake.serve_forever, daemon=True).start()
    srv = uvicorn.Server(
        uvicorn.Config(
            agent.build(gateway_card()), host="127.0.0.1", port=ap, log_level="warning"
        )
    )
    threading.Thread(target=srv.run, daemon=True).start()
    for _ in range(50):
        try:
            httpx.get(f"http://127.0.0.1:{ap}/health")
            break
        except httpx.HTTPError:
            time.sleep(0.1)
    yield f"http://127.0.0.1:{fp}", f"http://127.0.0.1:{ap}"
    srv.should_exit = True
    fake.shutdown()


def check(definition: str, obj: dict) -> None:
    """Kiểm obj theo $defs/<definition> của bundle hợp đồng A2A."""
    errors = list(
        Draft202012Validator({**BUNDLE, "$ref": f"#/$defs/{definition}"}).iter_errors(
            obj
        )
    )
    assert not errors, f"{definition}: {errors[0].json_path} {errors[0].message[:300]}"


def put_obj(base: str, path: str, data: bytes) -> dict:
    Fake.objects[path] = data
    return {
        "url": base + path,
        "sha256": hashlib.sha256(data).hexdigest(),
        "sizeBytes": len(data),
    }


URD = """# Tài liệu đặc tả yêu cầu người dùng (URD)
## 1. Giới thiệu
Liên hệ: an@vnpt.vn, 0912345678
## 2. Phạm vi
Hệ thống quản lý hồ sơ một cửa.
## 3. Thuật ngữ và viết tắt
URD: tài liệu đặc tả yêu cầu người dùng.
## 4. Đối tượng sử dụng
Cán bộ tiếp nhận, lãnh đạo phê duyệt.
## 5. Yêu cầu chức năng
Quy trình phê duyệt hồ sơ gồm ba bước.
## 6. Yêu cầu phi chức năng
"""


def run_body(base: str, cmd: str, urd: bytes, with_repo: bool = True) -> dict:
    tar = io.BytesIO()
    with tarfile.open(fileobj=tar, mode="w:gz") as tf:
        info = tarfile.TarInfo("src/main.py")
        info.size = 12
        tf.addfile(info, io.BytesIO(b"print('hi')\n"))
    run = {
        "schema": "ar.run.v1",
        "operation": "run",
        "agentCode": agent.CODE,
        "agentVersion": agent.VERSION,
        "correlation": {
            "jobId": "THU1",
            "commandId": cmd,
            "attempt": 1,
            "mode": "review",
            "waybillNo": "J-20261210-00001",
            "jobType": "URD_FORM_REVIEW",
        },
        "limits": {"deadline": "2030-01-01T00:00:00Z"},
        "execution": {
            "gatewayUrl": f"{base}/gw",
            "runToken": RUN_TOKEN,
            "wire": "vnpt_llm_v1",
            "providerType": "anthropic_api",
            "dataBoundary": "external_masked",
            "models": {"default": "claude-sonnet-5-5"},
            "provider": {
                "connectionId": "C1",
                "providerType": "anthropic_api",
                "model": "claude-sonnet-5-5",
                "keySource": "personal",
                "region": "external_masked",
            },
        },
        "inputs": [
            {
                "key": "urd",
                "files": [
                    {
                        "fileId": "f1",
                        "format": "md",
                        "name": "urd.md",
                        "ref": put_obj(base, f"/in/{cmd}/urd.md", urd),
                    }
                ],
            }
        ],
        "output": {
            "expiresAt": "2030-01-01T00:00:00Z",
            "slots": [
                {
                    "name": "result",
                    "url": f"{base}/out/{cmd}/result",
                    "maxBytes": 1 << 20,
                    "object": {"bucket": "ar-exchange", "key": f"THU1/{cmd}/result"},
                },
                {
                    "name": "artifact-1",
                    "url": f"{base}/out/{cmd}/artifact-1",
                    "maxBytes": 1 << 20,
                    "object": {
                        "bucket": "ar-artifacts",
                        "key": f"THU1/{cmd}/artifact-1",
                    },
                },
            ],
        },
        "errorOutput": {"url": f"{base}/out/{cmd}/error.json"},
    }
    if with_repo:
        run["repositories"] = [
            {
                "subsystemCode": "PH1",
                "scmConnectionId": "scm1",
                "repositoryPath": "nhom/kho",
                "commitV2": "a" * 40,
                "archiveV2": put_obj(base, f"/in/{cmd}/ph1.tar.gz", tar.getvalue()),
            }
        ]
    return run


def send(
    api: str, base: str, run: dict, mid: str, key: str = KEY, strict: bool = True
) -> httpx.Response:
    req = {
        "jsonrpc": "2.0",
        "id": mid,
        "method": "SendMessage",
        "params": {
            "message": {
                "messageId": mid,
                "role": "ROLE_USER",
                "parts": [{"data": run, "mediaType": "application/json"}],
            },
            "configuration": {
                "blocking": False,
                "pushNotificationConfig": {
                    "url": f"{base}/hook",
                    "token": "tok-1",
                    "authentication": {"scheme": "Bearer", "credentials": "tok-1"},
                },
            },
        },
    }
    if run and strict:
        check("JsonRpcRequest", req)  # lệnh thử đúng hợp đồng, như nền tảng gửi
    r = httpx.post(f"{api}/a2a", headers={"X-API-Key": key}, json=req)
    if r.status_code == 200:
        check("JsonRpcResponse", r.json())
    return r


def wait_final(task_id: str) -> list[dict]:
    for _ in range(100):
        mine = [
            h["statusUpdate"]
            for h in Fake.hooks
            if h["statusUpdate"]["taskId"] == task_id
        ]
        if any(u["final"] for u in mine):
            return mine
        time.sleep(0.05)
    raise AssertionError("không có callback kết thúc")


def test_card_follows_contract(env):
    _, api = env
    c = httpx.get(f"{api}/.well-known/agent-card.json").json()
    ext = c["capabilities"]["extensions"][0]
    assert (
        c["capabilities"]["pushNotifications"]
        and ext["uri"] == agent.EXT
        and ext["required"]
    )
    check("AgentCard", c)


def test_run_completes_with_result_document(env):
    base, api = env
    r = send(
        api,
        base,
        run_body(base, "100000000000000001", URD.encode()),
        "100000000000000001-1",
    ).json()
    tid = r["result"]["id"]
    ups = wait_final(tid)
    assert ups[-1]["status"]["state"] == "TASK_STATE_COMPLETED"
    labels = [
        u["metadata"]["progress"]["stepLabel"]
        for u in ups
        if "progress" in (u.get("metadata") or {})
    ]
    assert any(
        "bản chụp thành công, 1 tệp" in x for x in labels
    )  # kho: chỉ lấy về, báo thành công
    doc = json.loads(Fake.objects["/out/100000000000000001/result"])
    check("ResultDocument", doc)
    items = {i["criterionCode"]: i for i in doc["items"]}
    assert len(items) == 9
    assert (
        len(Fake.prompts) == 1
        and "<tieu_chi>" in Fake.prompts[0]
        and "BM-09 | Tiêu chí nghiệm thu" in Fake.prompts[0]
    )
    assert (
        "an@vnpt.vn" not in Fake.prompts[0] and "0912345678" not in Fake.prompts[0]
    )  # toàn văn đã che
    a = items["BM-01"]  # AI và luật cùng Đạt → giữ hạng / độ tin cậy của luật
    assert (a["verdict"], a["source"], a["evidenceGrade"], a["confidence"]) == (
        "pass",
        "ai_cross_check",
        "A",
        0.95,
    )
    assert (
        a["model"] == "claude-sonnet-5-5"
        and a["evidence"][0]["quote"] == "Liên hệ: [EMAIL], [PHONE]"
    )
    assert a["evidence"][0]["location"].startswith(
        'dòng 3 · mục "1. Giới thiệu"'
    )  # vị trí do agent tính
    b = items["BM-02"]  # AI quyết Không đạt (khác luật) → hạng C
    assert (b["verdict"], b["source"], b["evidenceGrade"], b["confidence"]) == (
        "fail",
        "ai",
        "C",
        0.6,
    )
    assert b["fixSuggestion"].startswith(
        "Bổ sung danh sách ngoài phạm vi — Khuyến nghị bởi: AI claude-sonnet-5-5"
    )
    assert "Luật kết luận đạt" in b["reason"]
    c = items["BM-05"]  # luật: chỉ nhắc tới (Cần người xem); AI: đạt, trích dẫn có thật
    assert (c["verdict"], c["source"], c["evidenceGrade"]) == ("pass", "ai", "C")
    assert (
        items["BM-07"]["verdict"] == "fail"
        and items["BM-07"]["source"] == "ai_cross_check"
    )  # mục trống
    assert doc["usage"]["byModel"][0].pop("durationMs") >= 0
    ids = doc["usage"]["byModel"][0].pop("requestIds")
    assert doc["usage"] == {
        "inputTokens": 100,
        "outputTokens": 20,
        "cacheReadTokens": 0,
        "cacheCreationTokens": 0,
        "calls": 1,
        "failedCalls": 0,
        "costUsd": 0,
        "models": ["claude-sonnet-5-5"],
        "byModel": [
            {
                "model": "claude-sonnet-5-5",
                "via": "gateway",
                "providerType": "anthropic_api",
                "calls": 1,
                "failedCalls": 0,
                "inputTokens": 100,
                "outputTokens": 20,
                "cacheReadTokens": 0,
                "cacheCreationTokens": 0,
            }
        ],
    }  # một lần gọi, đúng số API
    assert len(ids) <= 1
    report = Fake.objects["/out/100000000000000001/artifact-1"].decode()
    assert (
        "5/9 Đạt" in report
        and "9 tiêu chí trong một lần gọi" in report
        and "an@vnpt.vn" not in report
    )


def test_context_too_long_falls_back_to_sections(env):
    base, api = env
    Fake.prompts.clear()
    Fake.too_long = True
    try:
        tid = send(
            api,
            base,
            run_body(base, "100000000000000004", URD.encode(), False),
            "100000000000000004-1",
        ).json()
        assert (
            wait_final(tid["result"]["id"])[-1]["status"]["state"]
            == "TASK_STATE_COMPLETED"
        )
    finally:
        Fake.too_long = False
    doc = json.loads(Fake.objects["/out/100000000000000004/result"])
    assert len(Fake.prompts) == 1 + 5  # toàn văn bị từ chối, rồi 5 mục có nội dung
    items = {i["criterionCode"]: i for i in doc["items"]}
    assert items["BM-02"]["verdict"] == "fail" and items["BM-05"]["source"] == "rule"
    assert doc["usage"]["inputTokens"] == 500
    report = Fake.objects["/out/100000000000000004/artifact-1"].decode()
    assert "vượt ngữ cảnh của model — hỏi theo mục" in report


def test_same_message_id_returns_same_task(env):
    base, api = env
    run = run_body(base, "100000000000000002", URD.encode(), with_repo=False)
    a = send(api, base, run, "100000000000000002-1").json()["result"]["id"]
    b = send(api, base, run, "100000000000000002-1").json()["result"]["id"]
    assert a == b
    wait_final(a)
    got = httpx.post(
        f"{api}/a2a",
        headers={"X-API-Key": KEY},
        json={"jsonrpc": "2.0", "id": 1, "method": "GetTask", "params": {"id": a}},
    ).json()
    assert got["result"]["status"]["state"] == "TASK_STATE_COMPLETED"


def test_wrong_document_fails_with_user_action(env):
    base, api = env
    tid = send(
        api,
        base,
        run_body(base, "100000000000000003", b"# Bien ban hop\nNoi dung khac", False),
        "100000000000000003-1",
    ).json()["result"]["id"]
    assert wait_final(tid)[-1]["status"]["state"] == "TASK_STATE_FAILED"
    err = json.loads(Fake.objects["/out/100000000000000003/error.json"])
    assert (
        err["errorCode"] == "wrong_document_type"
        and err["userAction"]["inputKey"] == "urd"
    )
    check("ErrorDocument", err)


def test_bad_key_and_unknown_task(env):
    base, api = env
    assert send(api, base, {}, "x", key="sai").status_code == 401
    r = httpx.post(
        f"{api}/a2a",
        headers={"X-API-Key": KEY},
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "GetTask",
            "params": {"id": "khong-co"},
        },
    )
    assert (
        r.status_code == 200 and r.json()["error"]["code"] == -32001
    )  # nền tảng dùng để thử khoá


# ── chế độ directLlm: nền tảng giao kết nối AI (khoá mã hoá cho khoá công khai trong card), agent gọi thẳng ──────────
def test_card_declares_claude_cli(env):
    _, api = env
    d = httpx.get(f"{api}/.well-known/agent-card.json").json()["capabilities"][
        "extensions"
    ][0]["params"]["llmAccess"]["direct"]
    assert (
        d["providerTypes"] == ["anthropic_api", "claude_cli"]
        and "selfCredential" not in d
    )  # 1.5.0: ngừng dùng


def cli_run(base: str, api: str, cmd: str, token: str = "") -> dict:
    """directLlm claude_cli: token của kết nối đi trong phong bì; không token = lệnh sai 1.5.0 (thử agent tự báo lỗi)."""
    card = httpx.get(f"{api}/.well-known/agent-card.json").json()
    run = run_body(base, cmd, URD.encode(), with_repo=False)
    run.pop("execution")
    d = {
        "providerType": "claude_cli",
        "model": "claude-sonnet-5-5",
        "dataBoundary": "external_masked",
    }
    if token:
        from urd_agent import llm_envelope as env

        enc = card["capabilities"]["extensions"][0]["params"]["llmAccess"]["direct"][
            "credentialEncryption"
        ]
        d["credential"] = env.seal(
            json.dumps(
                {
                    "apiKey": token,
                    "commandId": cmd,
                    "agentCode": agent.CODE,
                    "agentVersion": agent.VERSION,
                    "exp": "2030-01-01T00:00:00Z",
                }
            ).encode(),
            _PUB,
            enc["keyId"],
        )
    run["directLlm"] = d
    return run


@pytest.mark.parametrize(
    ("cmd", "token"), [("100000000000000021", "sk-ant-oat-cua-nguoi-chay")]
)
def test_direct_claude_cli(env, cmd, token):
    """1.4.0 / 1.5.0: agent tự chạy Claude CLI (không qua gateway) bằng token của kết nối AI, đi trong phong bì."""
    base, api = env
    _CLI_LOG.write_text("")
    tid = send(api, base, cli_run(base, api, cmd, token), f"{cmd}-1").json()["result"][
        "id"
    ]
    ups = wait_final(tid)
    assert ups[-1]["status"]["state"] == "TASK_STATE_COMPLETED", ups[-1]
    calls = [json.loads(x) for x in _CLI_LOG.read_text().splitlines() if x]
    assert (
        len(calls) == 1 and calls[0]["oauth"] == token and calls[0]["apikey"] is None
    )  # không dùng đăng nhập riêng
    a = calls[0]["argv"]
    assert (
        a[:2] == ["-p", "--output-format"]
        and "--json-schema" in a
        and a[a.index("--model") + 1] == "claude-sonnet-5-5"
    )
    assert "--tools" in a and a[a.index("--tools") + 1] == ""  # không công cụ
    doc = json.loads(Fake.objects[f"/out/{cmd}/result"])
    check("ResultDocument", doc)
    [m] = doc["usage"]["byModel"]
    assert (
        m["via"],
        m["providerType"],
        m["calls"],
        m["outputTokens"],
        m["cacheCreationTokens"],
        m["requestIds"],
    ) == ("direct", "claude_cli", 1, 300, 5000, ["cli-sess-1"])
    everything = (
        json.dumps(doc)
        + json.dumps(Fake.hooks)
        + Fake.objects[f"/out/{cmd}/artifact-1"].decode()
    )
    assert CLI_OWN_TOKEN not in everything and (not token or token not in everything)


def sealed_direct(base: str, cmd: str, card: dict, **override: str) -> dict:
    from urd_agent import llm_envelope as env

    enc = card["capabilities"]["extensions"][0]["params"]["llmAccess"]["direct"][
        "credentialEncryption"
    ]
    payload = {
        "apiKey": DIRECT_API_KEY,
        "commandId": cmd,
        "agentCode": agent.CODE,
        "agentVersion": agent.VERSION,
        "exp": "2030-01-01T00:00:00Z",
    } | override
    return {
        "providerType": "anthropic_api",
        "model": "claude-sonnet-5-5",
        "baseUrl": f"{base}/direct",
        "dataBoundary": "external_masked",
        "modelAllowlist": ["claude-sonnet-5-5"],
        "maxOutputTokens": 8192,
        "connectionId": "aiThu01",
        "credential": env.seal(json.dumps(payload).encode(), _PUB, enc["keyId"]),
    }


def direct_run(base: str, api: str, cmd: str, **override: str) -> dict:
    card = httpx.get(f"{api}/.well-known/agent-card.json").json()
    run = run_body(base, cmd, URD.encode(), with_repo=False)
    run.pop("execution")
    run["directLlm"] = sealed_direct(base, cmd, card, **override)
    return run


def test_card_publishes_public_key_only(env):
    _, api = env
    c = httpx.get(f"{api}/.well-known/agent-card.json").json()
    access = c["capabilities"]["extensions"][0]["params"]["llmAccess"]
    assert access["modes"] == ["gateway", "direct"]
    jwk = access["direct"]["credentialEncryption"]["publicKeyJwk"]
    assert (
        set(jwk) == {"kty", "n", "e", "kid"} and "d" not in jwk
    )  # không lộ phần bí mật của khoá


def test_direct_llm_runs_and_reports_provider_usage(env):
    base, api = env
    Fake.prompts.clear()
    cmd = "100000000000000010"
    tid = send(api, base, direct_run(base, api, cmd), f"{cmd}-1").json()["result"]["id"]
    ups = wait_final(tid)
    assert ups[-1]["status"]["state"] == "TASK_STATE_COMPLETED"
    doc = json.loads(Fake.objects[f"/out/{cmd}/result"])
    check("ResultDocument", doc)
    assert len(Fake.prompts) == 1
    assert doc["usage"]["byModel"][0].pop("durationMs") >= 0
    assert doc["usage"]["byModel"] == [
        {
            "model": "claude-sonnet-5-5-20261201",
            "via": "direct",
            "providerType": "anthropic_api",
            "calls": 1,
            "failedCalls": 0,
            "inputTokens": 100,
            "outputTokens": 20,
            "cacheReadTokens": 50,
            "cacheCreationTokens": 300,
            "requestIds": ["msg_1"],
        }
    ]
    snaps = [
        u["metadata"]["usage"] for u in ups if "usage" in (u.get("metadata") or {})
    ]
    assert snaps and snaps[-1]["byModel"][0]["requestIds"] == [
        "msg_1"
    ]  # 1.3.0: callback mang usage cộng dồn
    assert (
        doc["usage"]["inputTokens"],
        doc["usage"]["cacheReadTokens"],
        doc["usage"]["cacheCreationTokens"],
    ) == (100, 50, 300)
    report = Fake.objects[f"/out/{cmd}/artifact-1"].decode()
    assert "gọi trực tiếp nhà cung cấp" in report
    everything = json.dumps(doc) + report + json.dumps(Fake.hooks)
    assert DIRECT_API_KEY not in everything  # khoá không rò ra đầu ra


def test_direct_envelope_bound_to_command(env):
    base, api = env
    cmd = "100000000000000011"
    tid = send(
        api,
        base,
        direct_run(base, api, cmd, commandId="100000000000000099"),
        f"{cmd}-1",
    ).json()["result"]["id"]
    assert wait_final(tid)[-1]["status"]["state"] == "TASK_STATE_FAILED"
    err = json.loads(Fake.objects[f"/out/{cmd}/error.json"])
    check("ErrorDocument", err)
    assert (
        err["errorCode"] == "invalid_command"
        and "không thuộc lượt chạy" in err["detail"]
    )
    assert DIRECT_API_KEY not in json.dumps(err)


def test_direct_and_execution_together_rejected(env):
    base, api = env
    cmd = "100000000000000012"
    run = direct_run(base, api, cmd)
    run["execution"] = run_body(base, "100000000000000013", b"x")["execution"]
    with pytest.raises(
        AssertionError, match="JsonRpcRequest"
    ):  # hợp đồng cấm có cả hai
        send(api, base, run, f"{cmd}-1")
    r = httpx.post(
        f"{api}/a2a",
        headers={"X-API-Key": KEY},
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "SendMessage",
            "params": {
                "message": {
                    "messageId": f"{cmd}-1",
                    "role": "ROLE_USER",
                    "parts": [{"data": run}],
                },
                "configuration": {
                    "pushNotificationConfig": {
                        "url": f"{base}/hook",
                        "token": "tok-1",
                        "authentication": {"scheme": "Bearer", "credentials": "tok-1"},
                    }
                },
            },
        },
    ).json()
    assert wait_final(r["result"]["id"])[-1]["status"]["state"] == "TASK_STATE_FAILED"
    assert (
        json.loads(Fake.objects[f"/out/{cmd}/error.json"])["errorCode"]
        == "invalid_command"
    )


# ── 0.6.0: card chỉ khai direct — không dùng LLM gateway; nền tảng giao khoá API + loại LLM + model ─────────────────
def test_v060_card_direct_only(env_direct):
    _, api = env_direct
    c = httpx.get(f"{api}/.well-known/agent-card.json").json()
    check("AgentCard", c)
    p = c["capabilities"]["extensions"][0]["params"]
    assert (
        p["agentVersion"] == "0.6.0"
        and p["llmAccess"]["modes"] == ["direct"]
        and "wires" not in p
    )
    d = p["llmAccess"]["direct"]
    assert (
        d["providerTypes"] == ["anthropic_api", "claude_cli"]
        and "selfCredential" not in d
    )  # khoá luôn do nền tảng giao
    assert d["needs"] == ["apiKey", "model", "baseUrl"]


def _failed(api: str, base: str, run: dict, cmd: str, strict: bool = True) -> dict:
    tid = send(api, base, run, f"{cmd}-1", strict=strict).json()["result"]["id"]
    ups = wait_final(tid)
    assert ups[-1]["status"]["state"] == "TASK_STATE_FAILED", ups[-1]
    err = json.loads(Fake.objects[f"/out/{cmd}/error.json"])
    check("ErrorDocument", err)
    return err


def test_v060_without_key_agent_reports_error(env_direct):
    """Lệnh không có directLlm (nền tảng không giao được khoá) → agent tự báo lỗi kèm việc người chạy cần làm."""
    base, api = env_direct
    cmd = "100000000000000030"
    run = run_body(base, cmd, URD.encode(), with_repo=False)
    run.pop("execution")
    err = _failed(api, base, run, cmd)
    assert (err["errorCode"], err["messageCode"], err["retryable"]) == (
        "invalid_command",
        "AGT-004",
        False,
    )
    assert (
        err["userAction"]["title"] == "Chọn kết nối AI có khoá API"
        and "usage" not in err
    )


def test_v060_claude_cli_without_token_reports_error(env_direct):
    base, api = env_direct
    cmd = "100000000000000031"
    _CLI_LOG.write_text("")
    err = _failed(
        api, base, cli_run(base, api, cmd), cmd, strict=False
    )  # lệnh sai 1.5.0: claude_cli thiếu credential
    assert (
        err["messageCode"] == "AGT-004" and _CLI_LOG.read_text() == ""
    )  # không chạy CLI bằng đăng nhập của agent


def test_v060_rejects_gateway_execution(env_direct):
    base, api = env_direct
    cmd = "100000000000000032"
    err = _failed(api, base, run_body(base, cmd, URD.encode(), with_repo=False), cmd)
    assert (
        err["errorCode"] == "invalid_command"
        and "không dùng LLM gateway" in err["detail"]
    )


@pytest.mark.parametrize("provider", ["anthropic_api", "claude_cli"])
def test_v060_runs_with_platform_key_and_reports_usage(env_direct, provider):
    """Có khoá API + loại LLM + model từ nền tảng → chấm bình thường, usage byModel (via direct, requestIds) về nền tảng
    ở khe result và trong callback đang chạy."""
    base, api = env_direct
    cmd = "10000000000000004" + ("0" if provider == "anthropic_api" else "1")
    _CLI_LOG.write_text("")
    run = (
        direct_run(base, api, cmd)
        if provider == "anthropic_api"
        else cli_run(base, api, cmd, "sk-ant-oat-cua-ket-noi")
    )
    tid = send(api, base, run, f"{cmd}-1").json()["result"]["id"]
    ups = wait_final(tid)
    assert ups[-1]["status"]["state"] == "TASK_STATE_COMPLETED", ups[-1]
    for u in ups:
        check("StatusUpdateEvent", {"statusUpdate": u})
    doc = json.loads(Fake.objects[f"/out/{cmd}/result"])
    check("ResultDocument", doc)
    [m] = doc["usage"]["byModel"]
    assert (
        m["via"] == "direct"
        and m["providerType"] == provider
        and m["calls"] == 1
        and m["requestIds"]
    )
    snaps = [
        u["metadata"]["usage"] for u in ups if "usage" in (u.get("metadata") or {})
    ]
    assert snaps and snaps[-1]["byModel"][0]["requestIds"] == m["requestIds"]
    if provider == "claude_cli":
        assert (
            json.loads(_CLI_LOG.read_text().splitlines()[0])["oauth"]
            == "sk-ant-oat-cua-ket-noi"
        )


def test_v060_model_outside_connection_rejected(env_direct):
    """Như gateway: model phải thuộc modelAllowlist của kết nối AI."""
    base, api = env_direct
    cmd = "100000000000000050"
    run = direct_run(base, api, cmd)
    run["directLlm"]["modelAllowlist"] = ["claude-haiku-5-5"]
    err = _failed(api, base, run, cmd)
    assert (
        err["errorCode"] == "invalid_command"
        and "không thuộc kết nối AI" in err["detail"]
    )


# ── bản card gateway (agent-card-gateway.yaml, agent-urd-sample-gw): cách 1 qua LLM gateway, kho bằng bản chụp ────────
@pytest.fixture(scope="module")
def env_gw(env):
    """Agent chạy bằng AGENT_CARD_FILE=agent-card-gateway.yaml — cùng image, cùng bộ mã với card 0.6.0 chỉ direct."""
    srv, api = serve(agent.build(agent.load_card("agent-card-gateway.yaml")))
    yield env[0], api
    srv.should_exit = True


def gw_run(base: str, cmd: str) -> dict:
    run = run_body(
        base, cmd, URD.encode()
    )  # execution (gateway) + kho bằng archiveV2 (bản chụp)
    run["agentCode"], run["agentVersion"] = "agent-urd-sample-gw", "0.6.1"
    return run


def test_gateway_card_variant(env_gw):
    _, api = env_gw
    c = httpx.get(f"{api}/.well-known/agent-card.json").json()
    check("AgentCard", c)
    p = c["capabilities"]["extensions"][0]["params"]
    assert (
        p["agentCode"],
        p["agentVersion"],
        p["declaration"]["integration"]["code"],
    ) == ("agent-urd-sample-gw", "0.6.1", "URDGW")
    assert p["llmAccess"] == {"modes": ["gateway"]} and p["wires"] == [
        "vnpt_llm_v1"
    ]  # khoá agent có sẵn cũng không thêm direct
    [repo] = [i["repo"] for i in p["declaration"]["inputs"] if i["kind"] == "repo"]
    assert repo["access"] == ["snapshot", "pat"]
    assert c["supportedInterfaces"][0]["url"].endswith("/a2a")


def test_gateway_card_runs_via_gateway(env_gw):
    base, api = env_gw
    cmd = "100000000000000060"
    tid = send(api, base, gw_run(base, cmd), f"{cmd}-1").json()["result"]["id"]
    ups = wait_final(tid)
    assert ups[-1]["status"]["state"] == "TASK_STATE_COMPLETED", ups[-1]
    labels = [
        u["metadata"]["progress"]["stepLabel"]
        for u in ups
        if "progress" in (u.get("metadata") or {})
    ]
    assert any("bản chụp thành công, 1 tệp" in x for x in labels)
    doc = json.loads(Fake.objects[f"/out/{cmd}/result"])
    check("ResultDocument", doc)
    [m] = doc["usage"]["byModel"]
    assert (m["via"], m["providerType"], m["calls"]) == ("gateway", "anthropic_api", 1)
    assert {i["agentVersion"] for i in doc["items"]} == {"0.6.1"}


def test_gateway_key_rejected_is_not_retried(env_gw):
    """LLMGW-471 (502): gọi đúng một lần, báo provider_not_allowed kèm việc cần làm."""
    base, api = env_gw
    cmd = "100000000000000062"
    Fake.prompts.clear()
    Fake.key_rejected = True
    try:
        err = _failed(api, base, gw_run(base, cmd), cmd)
    finally:
        Fake.key_rejected = False
    assert len(Fake.prompts) == 1
    assert (
        err["errorCode"] == "provider_not_allowed"
        and err["userAction"]["title"] == "Kiểm tra khoá API của kết nối AI"
    )


def test_gateway_card_rejects_direct_llm(env_gw, env_direct):
    """Card gateway không khai direct: lệnh mang directLlm là lệnh sai → invalid_command (không mở phong bì)."""
    base, api = env_gw
    cmd = "100000000000000061"
    run = gw_run(base, cmd)
    run.pop("execution")
    run["directLlm"] = sealed_direct(
        base, cmd, httpx.get(f"{env_direct[1]}/.well-known/agent-card.json").json()
    )
    err = _failed(api, base, run, cmd)
    assert err["errorCode"] == "invalid_command" and "directLlm" in err["detail"]
