"""Bản giả giữ trạng thái trong bộ nhớ.

SkillRegistry (MLflow), Evaluator, các tiến trình API (launcher + HTTP) và đồng hồ.
"""

import copy
from functools import cache
from pathlib import Path
from types import SimpleNamespace

import httpx
import yaml

from skillops.a2a.card import AgentCard
from skillops.a2a.envelope import DirectKey, generate_keypair
from skillops.config import SkillConfig
from skillops.evaluation import EvalOutcome

DECLARATION = Path(__file__).parent / "data" / "a2a" / "agent-card.yaml"


@cache
def card_key() -> DirectKey:
    """Khoá agent dùng chung cho card giả (sinh một lần)."""
    return DirectKey(generate_keypair()[0])


def agent_card(code: str, version: str, max_active: int = 2) -> dict:
    """Card hợp lệ như một tiến trình agent A2A trả ở A1."""
    decl = copy.deepcopy(yaml.safe_load(DECLARATION.read_text(encoding="utf-8")))
    card = AgentCard.compose(decl, code, version)
    card.params["limits"]["maxActiveTasks"] = max_active
    key = card_key()
    card = card.with_direct_key(key.key_id, key.public_jwk, cli_available=True)
    return card.render("http://gw.test:8000/a2a")


class VersionFactory:
    """Tạo SkillVersion giả (version, tags, status, digest)."""

    @staticmethod
    def make(version, tags=None, status="draft", digest="abc123def4567890"):
        """Một SkillVersion giả; tags được copy để test sửa không ảnh hưởng nhau."""
        return SimpleNamespace(
            version=version, tags=dict(tags or {}), status=status, digest=digest
        )


class FakeRegistry:
    """Cùng giao diện với SkillRegistry, ghi lại các lời gọi vào `calls`."""

    def __init__(self, versions=(), alias_version=None, pull_dir=None, skill=None):
        """versions: các SkillVersion giả; pull_dir: thư mục trả về khi pull."""
        self.skill = skill or SkillConfig("phan-loai-van-ban")
        self.name = self.skill.name
        self.tracking_uri = "http://127.0.0.1:9"
        self.versions = {v.version: v for v in versions}
        self.alias_version = alias_version
        self.pull_dir = pull_dir
        self.calls = []

    def uri(self, ref=None):
        """URI của skill như SkillRegistry.uri."""
        return self.skill.uri(ref)

    def register(self, skill_dir, *, status="draft"):
        """Thêm version mới, số tiếp theo."""
        version = max(self.versions, default=0) + 1
        self.versions[version] = VersionFactory.make(version, status=status)
        self.calls.append(("register", str(skill_dir)))
        return self.versions[version]

    def get(self, version):
        """Version theo số."""
        return self.versions[int(version)]

    def get_by_alias(self, alias=None):
        """Version đang mang alias (chỉ có alias của config)."""
        if alias not in (None, self.skill.alias):
            return None
        return self.versions.get(self.alias_version)

    def resolve(self, name, version=None):
        """Như ProjectRegistry.resolve: version nếu có, không thì version mang alias."""
        self.calls.append(("resolve", name, version))
        return self.get(version) if version is not None else self.get_by_alias()

    def pull(self, version):
        """Trả về pull_dir, ghi lại lời gọi."""
        self.calls.append(("pull", version))
        return self.pull_dir

    def set_tags(self, version, tags):
        """Gắn tag (giá trị thành chuỗi như MLflow)."""
        self.calls.append(("set_tags", version, tags))
        self.versions[version].tags.update({k: str(v) for k, v in tags.items()})

    def set_status(self, version, status):
        """Đổi status của version."""
        self.calls.append(("set_status", version, status))
        self.versions[version].status = status

    def set_alias(self, version, alias=None):
        """Chuyển alias của config sang version."""
        self.calls.append(("set_alias", version, alias))
        self.alias_version = version


class FakeEvaluator:
    """Evaluator không gọi MLflow: trả metric cho trước, giữ gate thật của config."""

    def __init__(self, gate, metrics):
        """gate: Gate thật; metrics: metric trả về cho mọi lần chấm."""
        self.gate, self.metrics, self.calls = gate, metrics, []

    def evaluate(self, skill_dir, target):
        """Ghi lại lời gọi, trả EvalOutcome với metric cho trước."""
        self.calls.append((skill_dir, target))
        failed = self.gate.failures(self.metrics)
        return EvalOutcome("run-1", dict(self.metrics), [], failed)


class FakeCluster:
    """Các "tiến trình agent" giả: thay ProcessLauncher, `client()` trả lời HTTP.

    behavior[version] chỉnh cách một version trả lời: "ok" (mặc định), "down"
    (không mở cổng), "crash" (thoát ngay sau khi bật), "wrong_digest", "card_500"
    (card lỗi), "other_card" (phần khai báo khác: maxActiveTasks khác).
    """

    def __init__(self, digest="abc123def4567890", agent=("phan-loai-van-ban", "1.0.0")):
        """Chưa có tiến trình nào; pid giả bắt đầu từ 1001."""
        self.digest = digest
        self.agent = agent
        self.behavior = {}
        self.procs = {}  # pid -> {deploy_id, version, port, running}
        self.calls = []
        self._next_pid = 1000

    # ---------- launcher ----------
    def free_port(self, used):
        """Cổng đầu tiên từ 8101 chưa dùng."""
        port = 8101
        busy = {p["port"] for p in self.procs.values() if p["running"]}
        while port in used or port in busy:
            port += 1
        return port

    def start(self, name, version, deploy_id, port, prefix):
        """Bật tiến trình giả; "crash" thì thoát ngay."""
        self._next_pid += 1
        self.procs[self._next_pid] = {
            "deploy_id": deploy_id,
            "version": version,
            "port": port,
            "running": self.behavior.get(version) != "crash",
        }
        self.calls.append(("start", name, version, port, prefix))
        return self._next_pid

    @staticmethod
    def log_file(deploy_id):
        """File log của một deployment (như ProcessLauncher.log_file)."""
        return f"logs/{deploy_id}.log"

    def is_running(self, pid):
        """Tiến trình giả còn chạy không."""
        return bool(pid) and pid in self.procs and self.procs[pid]["running"]

    def stop(self, pid, port, grace_s=10):
        """Tắt tiến trình giả."""
        self.calls.append(("stop", pid, port, grace_s))
        if pid in self.procs:
            self.procs[pid]["running"] = False
        return True

    def running_versions(self):
        """Các version đang chạy (sắp xếp)."""
        return sorted(p["version"] for p in self.procs.values() if p["running"])

    # ---------- HTTP ----------
    def _proc_at(self, port):
        """Tiến trình đang chạy ở cổng, None nếu không có."""
        procs = self.procs.values()
        return next((p for p in procs if p["port"] == port and p["running"]), None)

    def handler(self, request):
        """Trả lời /health và card thay cho tiến trình agent ở cổng đích."""
        proc = self._proc_at(request.url.port)
        if proc is None or self.behavior.get(proc["version"]) == "down":
            raise httpx.ConnectError("connection refused", request=request)
        how = self.behavior.get(proc["version"], "ok")
        if request.url.path == "/health":
            return httpx.Response(
                200,
                json={
                    "status": "UP",
                    "version": proc["version"],
                    "digest": "ffff" if how == "wrong_digest" else self.digest,
                    "deployment_id": proc["deploy_id"],
                },
            )
        if request.url.path == "/.well-known/agent-card.json":
            if how == "card_500":
                return httpx.Response(500, json={"detail": "boom"})
            other = 9 if how == "other_card" else 2
            return httpx.Response(200, json=agent_card(*self.agent, max_active=other))
        return httpx.Response(404)

    def client(self):
        """httpx.Client đi qua handler giả."""
        return httpx.Client(transport=httpx.MockTransport(self.handler))


class FakeClock:
    """Đồng hồ giả: sleep() chỉ cộng thời gian, gọi on_sleep để giả lập traffic."""

    def __init__(self):
        """Bắt đầu ở 0, chưa có hook."""
        self.t = 0.0
        self.on_sleep = None

    def __call__(self):
        """Thời điểm hiện tại (như time.monotonic)."""
        return self.t

    def sleep(self, s):
        """Cộng thời gian (tối thiểu 0.01s), gọi hook nếu có."""
        self.t += max(s, 0.01)
        if self.on_sleep:
            self.on_sleep()
