"""Smoke test khi deploy: gửi lệnh mẫu thẳng vào bản build mới, như BE gọi agent.

Mỗi lệnh mẫu (`skills.<tên>.a2a.smoke_commands`, CommandSpec) đi đúng đường hợp đồng:
FakePlatform đặt tệp lên URL ký sẵn, đóng phong bì directLlm bằng khoá của agent,
gửi SendMessage (X-API-Key của project) tới `<bản mới>/a2a`, chờ callback cuối.
Đạt khi trạng thái cuối đúng `expect` (mặc định COMPLETED) và khe result (nếu
COMPLETED) đúng schema ResultDocument.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx

from skillops.a2a.envelope import DirectKey
from skillops.a2a.schema import ContractSchema
from skillops.a2a.testing import CommandSpec, FakePlatform
from skillops.config import A2AConfig
from skillops.utils import LogManager

log = LogManager().get_logger(__name__)

DEFAULT_TIMEOUT_S = 600


class SmokeError(RuntimeError):
    """Lệnh mẫu không đạt."""


class SmokeRunner:
    """Chạy các lệnh mẫu vào một bản build qua nền tảng giả."""

    def __init__(
        self,
        a2a: A2AConfig,
        root: Path,
        http: httpx.Client,
        timeout_s: float = DEFAULT_TIMEOUT_S,
    ) -> None:
        """a2a: định danh + khoá của agent; root: gốc đường dẫn của lệnh mẫu."""
        self.a2a = a2a
        self.root = Path(root)
        self.http = http
        self.timeout_s = timeout_s

    def key(self) -> DirectKey | None:
        """Khoá của agent (để đóng phong bì directLlm của lệnh mẫu)."""
        path = self.a2a.private_key_file
        if not path:
            return None
        p = Path(path)
        return DirectKey.from_file(p if p.is_absolute() else self.root / p)

    def run(self, url: str, commands: tuple[str, ...] | list[str]) -> int:
        """Chạy lần lượt; lệnh đầu tiên không đạt -> SmokeError. Trả số lệnh đã chạy."""
        key = self.key()
        platform = FakePlatform()
        try:
            for n, rel in enumerate(commands, 1):
                spec = CommandSpec.load(self.root / rel)
                self.one(platform, url, spec, key, f"lệnh {n} ({rel})")
        finally:
            platform.close()
        return len(commands)

    def one(
        self,
        platform: FakePlatform,
        url: str,
        spec: CommandSpec,
        key: DirectKey | None,
        label: str,
    ) -> dict[str, Any]:
        """Một lệnh mẫu; trả callback cuối."""
        agent = (self.a2a.agent_code, self.a2a.agent_version)
        try:
            cmd = platform.build(spec, agent, key)
        except (OSError, ValueError) as e:
            raise SmokeError(f"{label}: không dựng được lệnh ({e})") from e
        body = {
            "jsonrpc": "2.0",
            "id": f"smoke-{cmd['correlation']['commandId']}",
            "method": "SendMessage",
            "params": platform.send_params(cmd),
        }
        headers = {"X-API-Key": self.a2a.api_keys[0]} if self.a2a.api_keys else {}
        try:
            r = self.http.post(f"{url}/a2a", json=body, headers=headers)
        except httpx.TransportError as e:
            raise SmokeError(f"{label}: lỗi kết nối {type(e).__name__}") from e
        reply = r.json() if r.status_code == 200 else {}
        task_id = (reply.get("result") or {}).get("id")
        if not task_id:
            raise SmokeError(f"{label}: SendMessage HTTP {r.status_code} {reply}"[:300])
        try:
            final = platform.wait_final(task_id, self.timeout_s)
        except TimeoutError as e:
            raise SmokeError(f"{label}: {e}") from e
        state = str(final["status"]["state"]).removeprefix("TASK_STATE_")
        cid = cmd["correlation"]["commandId"]
        if state != spec.expect:
            err = platform.read_json(f"{cid}/error.json") or {}
            raise SmokeError(
                f"{label}: {state}, mong {spec.expect} "
                f"({err.get('messageCode')}: {err.get('detail')})"
            )
        if state == "COMPLETED":
            doc = platform.read_json(f"{cid}/result")
            if errors := ContractSchema().errors("ResultDocument", doc):
                raise SmokeError(f"{label}: result sai hợp đồng: {errors[:2]}")
        log.info("deploy.smoke.command", "Lệnh mẫu đạt", command=label, state=state)
        return final
