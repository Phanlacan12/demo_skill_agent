"""Bộ kiểm hợp đồng A2A cho một agent đang chạy: đóng vai BE của nền tảng.

Chỉ cần địa chỉ gốc, khoá và một lệnh mẫu, nên chạy như nhau vào agent mẫu
`agent-urd-sample`, một tiến trình agent skillops, hay gateway của project (kể cả khi
đang canary). Qua như nhau nghĩa là BE không phân biệt được chúng: "BE chỉ thấy một
agent" (docs/chuan-hoa-a2a.md).

    target = Target("http://gw/urd-audit/1.0.0", ("khoá 1", "khoá 2"), agent)
    results = Conformance(target, spec, set_delay=provider.set_delay).run()
    assert not [r for r in results if not r.ok]

Mã kiểm theo template_a2a/agent-a2a/v1 (vi-du-api-curl.md): A0–A4 nền tảng gọi agent;
E1, E2, P3, B5 agent gọi ra ngoài; ERR bảng mã lỗi. `set_delay(giây)` làm chậm nhà cung
cấp AI giả để kiểm lúc task đang chạy; không có thì bỏ qua các mục đó.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import httpx

from skillops.a2a import EXT
from skillops.a2a.envelope import b64url_decode, seal
from skillops.a2a.schema import ContractSchema
from skillops.a2a.testing import CommandSpec, FakePlatform

UNKNOWN_TASK = "khong-co-task-nay"
SLOW_S = 1.5
WAIT_S = 120


@dataclass(frozen=True)
class Target:
    """Agent cần kiểm: địa chỉ gốc, các khoá đang nhận, (agentCode, agentVersion)."""

    url: str
    keys: tuple[str, ...]
    agent: tuple[str, str]


@dataclass(frozen=True)
class CheckResult:
    """Kết quả một mục kiểm."""

    code: str
    title: str
    ok: bool
    detail: str = ""

    def __str__(self) -> str:
        """Một dòng PASS / FAIL."""
        tail = f": {self.detail}" if self.detail else ""
        return f"{'PASS' if self.ok else 'FAIL'} {self.code} {self.title}{tail}"


class ContractViolation(AssertionError):
    """Agent trả lời khác hợp đồng."""


def need(condition: Any, message: str) -> None:
    """ContractViolation nếu điều kiện sai."""
    if not condition:
        raise ContractViolation(message)


class RecordingPlatform(FakePlatform):
    """FakePlatform ghi thêm thứ tự PUT / POST và header Authorization."""

    def __init__(self) -> None:
        """Chưa có sự kiện nào; `denied`: các đường dẫn trả 403."""
        self.events: list[tuple[str, str, str]] = []
        self.denied: set[str] = set()
        super().__init__()

    def _handler(self) -> Any:
        """Handler của FakePlatform, bọc do_GET / do_PUT / do_POST để ghi sự kiện."""
        base = super()._handler()
        methods = {
            f"do_{name}": self._recorder(name, getattr(base, f"do_{name}"))
            for name in ("GET", "PUT", "POST")
        }
        return type("RecordingHandler", (base,), methods)

    def _recorder(self, method: str, serve: Callable[[Any], None]) -> Any:
        """do_<METHOD> ghi (phương thức, đường dẫn, Authorization) rồi gọi `serve`."""

        def do(handler: Any) -> None:
            """Xử lý một request."""
            if method == "GET" and handler.path in self.denied:
                handler.send_response(403)
                handler.end_headers()
                return
            auth = handler.headers.get("Authorization") or ""
            self.events.append((method, handler.path, auth))
            serve(handler)

        return do


def jwk_to_pem(jwk: dict[str, str]) -> bytes:
    """Khoá công khai RSA trong card -> PEM (BE đóng phong bì từ card)."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    n, e = (int.from_bytes(b64url_decode(jwk[k]), "big") for k in ("n", "e"))
    key = rsa.RSAPublicNumbers(e, n).public_key()
    return key.public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )


@dataclass(frozen=True)
class Run:
    """Một lượt đã kết thúc."""

    task_id: str
    command_id: str
    token: str
    final: dict[str, Any]
    updates: list[dict[str, Any]]

    @property
    def state(self) -> str:
        """Trạng thái cuối, bỏ tiền tố TASK_STATE_."""
        return str(self.final["status"]["state"]).removeprefix("TASK_STATE_")


class Client:
    """BE giả: gọi A0–A4 của agent, dựng lệnh, chờ callback."""

    def __init__(self, target: Target, spec: CommandSpec) -> None:
        """spec: lệnh mẫu (đầu vào, tuỳ chọn, direct_llm) chạy được tới COMPLETED."""
        self.target = target
        self.spec = spec
        self.platform = RecordingPlatform()
        self.http = httpx.Client(timeout=30)
        self.schema = ContractSchema()
        self.card: dict[str, Any] = {}

    def close(self) -> None:
        """Đóng kết nối và nền tảng giả."""
        self.http.close()
        self.platform.close()

    def get(self, path: str) -> httpx.Response:
        """GET không kèm khoá (A0, A1)."""
        return self.http.get(f"{self.target.url}/{path}")

    @property
    def params(self) -> dict[str, Any]:
        """Phần AgentReviewExtension của card."""
        if not self.card:
            self.card = self.get(".well-known/agent-card.json").json()
        for ext in self.card["capabilities"]["extensions"]:
            if ext["uri"] == EXT:
                return dict(ext["params"])
        raise ContractViolation(f"card thiếu extension {EXT}")

    def post(self, body: Any, key: str | None = None) -> tuple[int, dict[str, Any]]:
        """POST /a2a; trả (mã HTTP, JSON đã kiểm JsonRpcResponse)."""
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        headers = {"Content-Type": "application/json"}
        headers["X-API-Key"] = self.target.keys[0] if key is None else key
        r = self.http.post(f"{self.target.url}/a2a", content=raw, headers=headers)
        reply = r.json()
        errors = self.schema.errors("JsonRpcResponse", reply)
        need(not errors, f"response sai JsonRpcResponse: {errors[:2]}")
        return r.status_code, reply

    def rpc(
        self, method: str, params: dict[str, Any], key: str | None = None
    ) -> tuple[int, dict[str, Any]]:
        """Một lời gọi JSON-RPC; `id` phải được trả lại nguyên vẹn."""
        rid = f"{method}-1"
        body = {"jsonrpc": "2.0", "id": rid, "method": method, "params": params}
        status, reply = self.post(body, key)
        if status == 200:
            need(reply["id"] == rid, f"id trả về {reply['id']!r}, đã gửi {rid!r}")
        return status, reply

    def error(self, method: str, params: dict[str, Any]) -> int | None:
        """Mã lỗi JSON-RPC của một lời gọi (None nếu thành công)."""
        _, reply = self.rpc(method, params)
        return (reply.get("error") or {}).get("code")

    # ---------- lệnh ----------
    def command(self, **llm: Any) -> dict[str, Any]:
        """Lệnh ar.run.v1 từ lệnh mẫu, directLlm đóng bằng khoá công khai trong card.

        llm: trường ghi đè của directLlm; `api_key`, `bind_command` đổi phong bì;
        `none=True`: lệnh không mang kết nối AI.
        """
        cmd = self.platform.command(
            self.target.agent, self.spec.inputs, options=dict(self.spec.options)
        )
        if self.spec.repositories:  # kho mã của lệnh mẫu (agent cần mã nguồn)
            cmd["repositories"] = self.platform.repositories(
                cmd, self.spec.repositories
            )
        job = self.params["declaration"]["jobTypes"][0]["code"]
        cmd["correlation"] |= {"waybillNo": "J-20261215-0001", "jobType": job}
        cid = cmd["correlation"]["commandId"]
        for slot in cmd["output"]["slots"]:
            key = f"kiem/{cid}/{slot['name']}"
            slot["object"] = {"bucket": "ar-exchange", "key": key}
        conf = self.spec.direct_llm
        if conf is None or llm.pop("none", False):
            return cmd
        bound = llm.pop("bind_command", cmd["correlation"]["commandId"])
        secret = llm.pop("api_key", conf["api_key"])
        payload = {
            "apiKey": secret,
            "exp": cmd["limits"]["deadline"],
            "commandId": bound,
            "agentCode": cmd["agentCode"],
            "agentVersion": cmd["agentVersion"],
        }
        enc = self.params["llmAccess"]["direct"]["credentialEncryption"]
        pem = jwk_to_pem(enc["publicKeyJwk"])
        cmd["directLlm"] = {
            "providerType": conf.get("provider", "anthropic_api"),
            "model": conf["model"],
            "modelAllowlist": [conf["model"]],
            "maxOutputTokens": 8192,
            "dataBoundary": "external_masked",
            "connectionId": "conformance",
            "baseUrl": conf["base_url"],
            "credential": seal(json.dumps(payload).encode(), pem, enc["keyId"]),
            **llm,
        }
        errors = self.schema.errors("RunCommand", cmd)
        need(not errors, f"bộ kiểm dựng lệnh sai RunCommand: {errors[:2]}")
        return cmd

    def send(
        self, cmd: dict[str, Any], message_id: str | None = None
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """SendMessage; trả (params đã gửi, response)."""
        params = self.platform.send_params(cmd, message_id)
        return params, self.rpc("SendMessage", params)[1]

    def start(self, cmd: dict[str, Any]) -> tuple[dict[str, Any], str]:
        """SendMessage phải thành công; trả (params, task id)."""
        params, reply = self.send(cmd)
        need("result" in reply, f"SendMessage lỗi: {reply.get('error')}")
        return params, str(reply["result"]["id"])

    def finish(self, params: dict[str, Any], task_id: str) -> Run:
        """Chờ callback cuối của task."""
        final = self.platform.wait_final(task_id, WAIT_S)
        push = params["configuration"]["pushNotificationConfig"]
        data = params["message"]["parts"][0]["data"]
        cid = data["correlation"]["commandId"]
        updates = self.platform.updates(task_id)
        return Run(task_id, cid, push["token"], final, updates)

    def run(self, cmd: dict[str, Any]) -> Run:
        """Chạy trọn một lệnh."""
        return self.finish(*self.start(cmd))

    def failed(self, cmd: dict[str, Any]) -> dict[str, Any]:
        """Lệnh phải kết thúc FAILED; trả error.json (đã kiểm schema)."""
        run = self.run(cmd)
        need(run.state == "FAILED", f"mong FAILED, nhận {run.state}")
        doc = self.platform.read_json(f"{run.command_id}/error.json")
        need(doc is not None, "FAILED nhưng không ghi error.json")
        errors = self.schema.errors("ErrorDocument", doc)
        need(not errors, f"error.json sai ErrorDocument: {errors[:2]}")
        need(
            self.platform.read(f"{run.command_id}/result") is None,
            "FAILED nhưng vẫn ghi khe result",
        )
        return dict(doc)


class Conformance:
    """Chạy các mục kiểm, mỗi mục độc lập; trả danh sách CheckResult."""

    def __init__(
        self,
        target: Target,
        spec: CommandSpec,
        set_delay: Callable[[float], None] | None = None,
    ) -> None:
        """spec.direct_llm cần `api_key`, `model`, `base_url` (nhà cung cấp giả)."""
        self.client = Client(target, spec)
        self.target = target
        self.set_delay = set_delay
        self._good: Run | None = None

    def run(self) -> list[CheckResult]:
        """Mọi mục kiểm theo thứ tự hợp đồng."""
        checks: list[tuple[str, str, Callable[[], None]]] = [
            ("A0", "health không cần khoá", self.health),
            (
                "A1",
                "card đúng schema và địa chỉ, chỉ có khoá công khai",
                self.agent_card,
            ),
            ("A2", "SendMessage trả Task ngay, messageId lặp trả task cũ", self.submit),
            ("A3", "GetTask task đã xong và id lạ", self.get_task),
            ("ERR", "bảng mã lỗi JSON-RPC", self.rpc_errors),
            ("ERR", "X-API-Key sai, thiếu, đang xoay", self.auth),
            ("P3", "callback: thứ tự, một final, usage cộng dồn", self.callbacks),
            ("E2", "result đúng hợp đồng, ghi trước callback cuối", self.slots),
            ("E1", "sha256 lệch, URL hết hạn", self.downloads),
            ("B5", "thiếu kết nối AI, phong bì, model, khoá sai", self.llm_errors),
            ("B5", "usage theo lần gọi AI", self.llm_usage),
        ]
        if self.set_delay is not None:
            checks += [
                ("A4", "huỷ giữa lượt và huỷ task đã xong", self.cancel),
                ("ERR", "đủ maxActiveTasks thì -32005", self.busy),
            ]
        try:
            return [self._one(*c) for c in checks]
        finally:
            self.client.close()

    @staticmethod
    def _one(code: str, title: str, check: Callable[[], None]) -> CheckResult:
        """Chạy một mục; mọi lỗi (kể cả agent không trả lời) là FAIL của mục đó."""
        try:
            check()
        except (AssertionError, httpx.HTTPError, TimeoutError) as e:
            return CheckResult(code, title, False, f"{type(e).__name__}: {e}"[:500])
        except (KeyError, TypeError, ValueError) as e:
            detail = f"không đọc được câu trả lời: {type(e).__name__}: {e}"
            return CheckResult(code, title, False, detail[:500])
        return CheckResult(code, title, True)

    @property
    def good(self) -> Run:
        """Một lượt COMPLETED, dùng chung cho các mục chỉ đọc."""
        if self._good is None:
            run = self.client.run(self.client.command())
            doc = self.client.platform.read_json(f"{run.command_id}/error.json")
            need(run.state == "COMPLETED", f"lệnh mẫu {run.state}: {doc}")
            self._good = run
        return self._good

    # ---------- A0–A4 ----------
    def health(self) -> None:
        """A0: 200 {status: UP}, không cần khoá."""
        r = self.client.get("health")
        need(r.status_code == 200, f"HTTP {r.status_code}")
        need(r.json().get("status") == "UP", f"thân {r.text[:100]}")

    def agent_card(self) -> None:
        """A1: card hợp lệ, đúng định danh, không lộ khoá bí mật."""
        r = self.client.get(".well-known/agent-card.json")
        need(r.status_code == 200, f"HTTP {r.status_code}")
        card = r.json()
        errors = self.client.schema.errors("AgentCard", card)
        need(not errors, f"sai schema: {errors[:2]}")
        url = card["supportedInterfaces"][0]["url"]
        need(url == f"{self.target.url}/a2a", f"interface {url}, gọi {self.target.url}")
        params = self.client.params
        agent = (params["agentCode"], params["agentVersion"])
        need(agent == self.target.agent, f"định danh {agent}")
        direct = params["llmAccess"]["direct"]
        jwk = direct["credentialEncryption"]["publicKeyJwk"]
        private = {"d", "p", "q", "dp", "dq", "qi"} & set(jwk)
        need(not private, f"card lộ khoá bí mật {private}")
        need("PRIVATE KEY" not in r.text, "card chứa PEM khoá bí mật")

    def submit(self) -> None:
        """A2: trả task chưa kết thúc; cùng messageId thì cùng task, chạy một lần."""
        params, reply = self.client.send(self.client.command())
        need("result" in reply, f"SendMessage lỗi: {reply.get('error')}")
        task = reply["result"]
        state = task["status"]["state"]
        need(state in ("TASK_STATE_SUBMITTED", "TASK_STATE_WORKING"), f"trả {state}")
        again = self.client.rpc("SendMessage", params)[1]
        need(again["result"]["id"] == task["id"], "messageId lặp tạo task mới")
        self.client.finish(params, task["id"])
        after = self.client.rpc("SendMessage", params)[1]
        need(after["result"]["id"] == task["id"], "gửi lại sau khi xong tạo task mới")

    def get_task(self) -> None:
        """A3: trạng thái cuối; id lạ là cách BE thử khoá."""
        _, reply = self.client.rpc("GetTask", {"id": self.good.task_id})
        state = reply["result"]["status"]["state"]
        need(state == "TASK_STATE_COMPLETED", f"task đã xong trả {state}")
        code = self.client.error("GetTask", {"id": UNKNOWN_TASK})
        need(code == -32001, f"id lạ trả {code}, mong -32001")

    def cancel(self) -> None:
        """A4: task đang chạy -> một callback CANCELED; task đã xong giữ nguyên."""
        assert self.set_delay is not None
        self.set_delay(SLOW_S)
        try:
            params, task_id = self.client.start(self.client.command())
            self._wait_working(task_id)
            _, reply = self.client.rpc("GetTask", {"id": task_id})
            state = reply["result"]["status"]["state"]
            need(state == "TASK_STATE_WORKING", f"GetTask lúc đang chạy trả {state}")
            _, reply = self.client.rpc("CancelTask", {"id": task_id})
            need("result" in reply, f"CancelTask lỗi: {reply.get('error')}")
            run = self.client.finish(params, task_id)
            need(run.state == "CANCELED", f"callback cuối là {run.state}")
            time.sleep(SLOW_S * 2)  # lời gọi AI đang dở xong cũng không báo gì thêm
            self._one_final(task_id)
        finally:
            self.set_delay(0)
        _, reply = self.client.rpc("CancelTask", {"id": self.good.task_id})
        state = reply["result"]["status"]["state"]
        need(state == "TASK_STATE_COMPLETED", f"huỷ task đã xong trả {state}")

    def _wait_working(self, task_id: str) -> None:
        """Chờ callback WORKING đầu tiên."""
        deadline = time.monotonic() + WAIT_S
        while not self.client.platform.updates(task_id):
            need(time.monotonic() < deadline, "không có callback WORKING")
            time.sleep(0.05)

    def _one_final(self, task_id: str) -> None:
        """Đúng một callback final. Tin tiến độ đang gửi dở có thể tới sau final:
        hợp đồng P3 cho phép, nền tảng trả 200 và bỏ qua."""
        finals = [bool(u["final"]) for u in self.client.platform.updates(task_id)]
        need(finals.count(True) == 1, f"{finals.count(True)} callback final")

    # ---------- lỗi ----------
    def rpc_errors(self) -> None:
        """Mã -32700, -32600, -32601, -32602 và trần thân 413."""
        client = self.client
        got = client.post(b"{khong phai json")[1].get("error", {}).get("code")
        need(got == -32700, f"thân không phải JSON: {got}, mong -32700")
        # thiếu method: skillops trả -32600, agent mẫu trả -32601; hợp đồng nhận cả hai
        got = client.post({"jsonrpc": "2.0", "id": "1"})[1].get("error", {}).get("code")
        need(got in (-32600, -32601), f"thiếu method: {got}, mong -32600 / -32601")
        got = client.error("KhongCo", {})
        need(got == -32601, f"method lạ: {got}, mong -32601")
        empty = {"message": {"messageId": "x", "role": "ROLE_USER", "parts": []}}
        got = client.error("SendMessage", empty)
        need(got == -32602, f"thiếu ar.run.v1: {got}, mong -32602")
        for field in ("agentCode", "agentVersion"):
            cmd = client.command() | {field: "9.9.9"}
            got = client.error("SendMessage", client.platform.send_params(cmd))
            need(got == -32602, f"sai {field}: {got}, mong -32602")
        limit = client.params["limits"]["maxRequestBytes"]
        status, _ = client.post(b" " * (limit + 1))
        need(status == 413, f"thân quá trần: HTTP {status}, mong 413")

    def auth(self) -> None:
        """401 + -32001 khi sai / thiếu khoá; mọi khoá đang xoay đều dùng được."""
        for key in ("sai-khoa", ""):
            status, reply = self.client.rpc("GetTask", {"id": UNKNOWN_TASK}, key)
            code = (reply.get("error") or {}).get("code")
            need(
                (status, code) == (401, -32001), f"khoá {key!r}: HTTP {status}, {code}"
            )
        for n, key in enumerate(self.target.keys, 1):
            status, reply = self.client.rpc("GetTask", {"id": UNKNOWN_TASK}, key)
            need(status == 200, f"khoá thứ {n} bị từ chối (HTTP {status})")

    def busy(self) -> None:
        """Gửi quá sức chứa một lệnh: -32005, và nhận lại được khi đã rảnh."""
        assert self.set_delay is not None
        client = self.client
        limit = int(client.params["limits"]["maxActiveTasks"])
        self.set_delay(SLOW_S)
        started = []
        code = None
        try:
            # nhiều bản build sau gateway: mỗi bản nhận tối đa `limit`
            for _ in range(limit * 4):
                params, reply = client.send(client.command())
                if "error" in reply:
                    code = reply["error"]["code"]
                    break
                started.append((params, str(reply["result"]["id"])))
            for _, task_id in started:
                client.rpc("CancelTask", {"id": task_id})
        finally:
            self.set_delay(0)
        need(len(started) >= limit, f"chỉ nhận {len(started)}/{limit} task")
        need(code == -32005, f"quá tải trả {code}, mong -32005")
        for params, task_id in started:
            client.finish(params, task_id)
        need(
            client.run(client.command()).state == "COMPLETED", "hết bận vẫn không chạy"
        )

    # ---------- agent gọi ra ----------
    def callbacks(self) -> None:
        """P3: khuôn, Bearer của task, thứ tự mốc, usage không giảm."""
        run = self.good
        for update in run.updates:
            errors = self.client.schema.errors(
                "StatusUpdateEvent", {"statusUpdate": update}
            )
            need(not errors, f"callback sai StatusUpdateEvent: {errors[:2]}")
        self._one_final(run.task_id)
        hook = f"/webhook/{run.token}"
        auths = {
            a for m, p, a in self.client.platform.events if (m, p) == ("POST", hook)
        }
        need(auths == {f"Bearer {run.token}"}, "callback sai Bearer token của task")
        metas = [u.get("metadata") or {} for u in run.updates]
        marks = [m["progress"]["milestone"] for m in metas if "progress" in m]
        need(marks and marks[0] == "read_started", f"mốc đầu {marks[:1]}")
        need("scoring_progress" in marks, f"thiếu scoring_progress: {marks}")
        for name in ("calls", "inputTokens", "outputTokens"):
            seen = [m["usage"][name] for m in metas if m.get("usage")]
            need(seen, "không callback nào mang usage")
            need(seen == sorted(seen), f"usage.{name} giảm: {seen}")

    def slots(self) -> None:
        """E2: ResultDocument hợp lệ, mọi PUT trước callback cuối."""
        run, platform = self.good, self.client.platform
        doc = platform.read_json(f"{run.command_id}/result")
        errors = self.client.schema.errors("ResultDocument", doc)
        need(not errors, f"result sai ResultDocument: {errors[:2]}")
        need(doc["commandId"] == run.command_id, "commandId không khớp lệnh")
        wrong = [
            i["criterionCode"]
            for i in doc["items"]
            if i["agentVersion"] != self.target.agent[1]
        ]
        need(not wrong, f"agentVersion sai ở {wrong[:3]}")
        need(platform.read(f"{run.command_id}/artifact-1"), "không ghi artifact-1")
        paths = [(m, p) for m, p, _ in platform.events]
        last_hook = max(
            n for n, e in enumerate(paths) if e == ("POST", f"/webhook/{run.token}")
        )
        puts = [
            n for n, (m, p) in enumerate(paths) if m == "PUT" and run.command_id in p
        ]
        need(max(puts) < last_hook, "ghi khe sau callback cuối")

    def downloads(self) -> None:
        """E1: INPUT-002 khi sha256 lệch, INPUT-003 thử lại được khi URL bị từ chối."""
        cmd = self.client.command()
        cmd["inputs"][0]["files"][0]["ref"]["sha256"] = "0" * 64
        doc = self.client.failed(cmd)
        got = doc["messageCode"]
        need(got == "INPUT-002", f"sha256 lệch: {got}, mong INPUT-002")
        cmd = self.client.command()
        url = cmd["inputs"][0]["files"][0]["ref"]["url"]
        self.client.platform.denied.add(url.removeprefix(self.client.platform.base))
        doc = self.client.failed(cmd)
        got = (doc["messageCode"], doc["retryable"])
        need(got == ("INPUT-003", True), f"URL 403: {got}, mong INPUT-003 retryable")

    def llm_errors(self) -> None:
        """B5: AGT-004 kèm userAction, phong bì lượt khác, model lạ, AGT-003."""
        doc = self.client.failed(self.client.command(none=True))
        got = doc["messageCode"]
        need(got == "AGT-004", f"không có directLlm: {got}, mong AGT-004")
        need(doc.get("userAction"), "AGT-004 thiếu userAction")
        self.client.failed(self.client.command(bind_command="lenh-khac"))
        doc = self.client.failed(self.client.command(modelAllowlist=["model-khac"]))
        got = doc["errorCode"]
        need(got == "invalid_command", f"model ngoài allowlist: {got}")
        doc = self.client.failed(self.client.command(api_key="sai-khoa-ai"))
        got = doc["messageCode"]
        need(got == "AGT-003", f"nhà cung cấp trả 401: {got}, mong AGT-003")

    def llm_usage(self) -> None:
        """B5: result mang usage đúng số lần gọi, mỗi lần một requestId."""
        doc = self.client.platform.read_json(f"{self.good.command_id}/result")
        rows = doc["usage"]["byModel"]
        need(rows, "usage.byModel rỗng")
        for row in rows:
            need(row["via"] == "direct", f"via={row['via']}")
            need(
                len(row["requestIds"]) == row["calls"],
                f"{len(row['requestIds'])} requestId cho {row['calls']} lần gọi",
            )
            need("durationMs" in row, "thiếu durationMs")
