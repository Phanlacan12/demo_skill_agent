"""Bản giả của SkillRegistry (MLflow), giữ trạng thái trong bộ nhớ."""

# pylint: disable=unused-argument  # giữ đúng chữ ký của SkillRegistry

from types import SimpleNamespace

from skillops.config import Settings


def make_version(version, tags=None, status="draft", digest="abc123def4567890"):
    return SimpleNamespace(version=version, tags=dict(tags or {}), status=status, digest=digest)


class FakeRegistry:
    def __init__(self, versions=(), alias_version=None, pull_dir=None):
        self.settings = Settings()
        self.name = self.settings.skill_name
        self.versions = {v.version: v for v in versions}
        self.alias_version = alias_version
        self.pull_dir = pull_dir
        self.calls = []

    def uri(self, ref=None):
        return self.settings.skill_uri(ref)

    def get(self, version):
        return self.versions[int(version)]

    def get_by_alias(self, alias=None):
        return self.versions.get(self.alias_version)

    def pull(self, version):
        self.calls.append(("pull", version))
        return self.pull_dir

    def set_tags(self, version, tags):
        self.calls.append(("set_tags", version, tags))
        self.versions[version].tags.update({k: str(v) for k, v in tags.items()})

    def set_status(self, version, status):
        self.calls.append(("set_status", version, status))
        self.versions[version].status = status

    def set_alias(self, version, alias=None):
        self.calls.append(("set_alias", version))
        self.alias_version = version


class FakeCluster:
    """Các "tiến trình API" giả: FakeLauncher bật/tắt, `transport` trả lời HTTP thay cho chúng.

    `behavior[version]` chỉnh cách một version trả lời: "ok" (mặc định), "down" (không mở cổng),
    "crash" (thoát ngay sau khi bật), "wrong_digest", "smoke_500".
    """

    def __init__(self, digest="abc123def4567890"):
        self.digest = digest
        self.behavior: dict[int, str] = {}
        self.procs: dict[int, dict] = {}  # pid -> {deploy_id, version, port, running}
        self.calls: list[tuple] = []
        self._next_pid = 1000

    # ---------- launcher ----------
    def free_port(self, used):
        port = 8101
        while port in used or any(p["port"] == port and p["running"] for p in self.procs.values()):
            port += 1
        return port

    def start(self, version, deploy_id, port):
        self._next_pid += 1
        running = self.behavior.get(version) != "crash"
        self.procs[self._next_pid] = {"deploy_id": deploy_id, "version": version, "port": port, "running": running}
        self.calls.append(("start", version, port))
        return self._next_pid

    def is_running(self, pid):
        return bool(pid) and pid in self.procs and self.procs[pid]["running"]

    def stop(self, pid, port, grace_s=10):
        self.calls.append(("stop", pid))
        if pid in self.procs:
            self.procs[pid]["running"] = False
        return True

    def running_versions(self):
        return sorted(p["version"] for p in self.procs.values() if p["running"])

    # ---------- HTTP ----------
    def _proc_at(self, port):
        return next((p for p in self.procs.values() if p["port"] == port and p["running"]), None)

    def handler(self, request):
        import httpx

        proc = self._proc_at(request.url.port)
        if proc is None or self.behavior.get(proc["version"]) == "down":
            raise httpx.ConnectError("connection refused", request=request)
        how = self.behavior.get(proc["version"], "ok")
        if request.url.path == "/health":
            digest = "ffff" if how == "wrong_digest" else self.digest
            return httpx.Response(
                200, json={"version": proc["version"], "digest": digest, "deployment_id": proc["deploy_id"]}
            )
        if request.url.path == "/v1/classify":
            if how == "smoke_500":
                return httpx.Response(500, json={"detail": "boom"})
            return httpx.Response(200, json={"don_vi": "Phòng X", "ly_do": "", "skill_version": proc["version"]})
        return httpx.Response(404)

    def client(self):
        import httpx

        return httpx.Client(transport=httpx.MockTransport(self.handler))


class FakeClock:
    """Đồng hồ giả: sleep() chỉ cộng thời gian, có thể gọi hook để mô phỏng traffic trong lúc chờ."""

    def __init__(self):
        self.t = 0.0
        self.on_sleep = None

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += max(s, 0.01)
        if self.on_sleep:
            self.on_sleep()
