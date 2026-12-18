"""Kiểm cả service: MLflow, Redis, gateway và các tiến trình agent thật, AI giả.

    docker compose up -d                 # ở gốc repo
    python kiem-thu/chay_service.py      # khoảng 8 phút, in PASS / FAIL từng kịch bản

Đóng hai vai: người deploy (gọi lệnh `skillops --project ...`) và BE (chỉ gọi địa chỉ
gateway). Không đụng bản thật: skill tên `urd-audit-kiem-thu`, project `kiem-thu-urd`,
Redis db 9. Xong thì tắt mọi tiến trình, xoá key Redis của project; các version đã
register ở lại MLflow dưới tên skill kiểm thử.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
import redis
import yaml
from fake_anthropic import FakeAnthropic
from tao_mau import make

from skillops.a2a.conformance import Client, Conformance, Target
from skillops.a2a.envelope import generate_keypair
from skillops.a2a.testing import CommandSpec
from skillops.config import (
    AGENT_TAG,
    AgentConfig,
    EvalConfig,
    MlflowConfig,
    SkillConfig,
    SkillOpsConfig,
)
from skillops.deploy.project import ProjectLoader
from skillops.deploy.state import StateStore
from skillops.pipeline import SkillOps

HERE = Path(__file__).resolve().parent
SKILL = HERE.parent / "phat-trien-skill/skills/v1/urd-audit"
NAME = "urd-audit-kiem-thu"
KEYS = ("kiem-thu-khoa-chinh-" + "a" * 24, "kiem-thu-khoa-cu-" + "b" * 24)
PORT = 8019
REDIS_URL = os.environ.get("KIEM_THU_REDIS_URL", "redis://localhost:6379/9")
CAPACITY = 4
CANARY_S = 100


class Service:
    """Thư mục chạy, project, gateway, các version kiểm thử."""

    def __init__(self, work: Path) -> None:
        """Sinh khoá, tài liệu mẫu, file project; bật AI giả."""
        self.work = work
        self.ai = FakeAnthropic().start()
        (work / "khoa.pem").write_bytes(generate_keypair()[0])
        self.urd, self.srs = make(work / "mau")
        self.project("1.0.0")

    # ---------- người phát triển skill ----------
    def variant(self, label: str, edit: Callable[[Path], None]) -> int:
        """Register một biến thể của skill v1; trả số version."""
        folder = self.work / label / NAME
        ignore = shutil.ignore_patterns("__pycache__")
        shutil.copytree(SKILL, folder, ignore=ignore)
        md = folder / "SKILL.md"
        text = md.read_text(encoding="utf-8")
        md.write_text(text.replace("name: urd-audit", f"name: {NAME}", 1), "utf-8")
        edit(folder)
        cfg = SkillOpsConfig(
            skill=SkillConfig(NAME),
            eval=EvalConfig(dataset="khong-dung.jsonl"),
            mlflow=MlflowConfig(os.environ["MLFLOW_TRACKING_URI"]),
            root=self.work,
        )
        ops = SkillOps(cfg)
        version = ops.register(folder)
        agent = AgentConfig(cls="scripts/urd_audit_agent.py:UrdAuditAgent")
        ops.registry.set_tags(version, {AGENT_TAG: agent.to_tag()})
        return version

    # ---------- người deploy ----------
    def project(self, agent_version: str) -> None:
        """Ghi file project (agent_version hiện hành)."""
        llm = {"model": "gia", "api_key": "sk-smoke", "base_url": self.ai.url}
        inputs = {"urd": [str(self.urd)], "srs": [str(self.srs)]}
        smoke = {"inputs": inputs, "direct_llm": llm}
        (self.work / "smoke.yaml").write_text(yaml.safe_dump(smoke), "utf-8")
        a2a = {
            "agent_code": "urd-audit",
            "agent_version": agent_version,
            "max_active_tasks": CAPACITY,
            "api_keys": list(KEYS),
            "private_key_file": "khoa.pem",
            "smoke_commands": ["smoke.yaml"],
        }
        canary = {"steps": [50, 100], "step_interval_s": CANARY_S}
        data = {
            "project": "kiem-thu-urd",
            "mlflow": {"tracking_uri": os.environ["MLFLOW_TRACKING_URI"]},
            "redis_url": REDIS_URL,
            "gateway": {"host": "127.0.0.1", "port": PORT},
            "api_port_range": "8381-8399",
            "rollout": {"canary": canary, "drain_timeout_s": 2},
            "skills": {NAME: {"a2a": a2a}},
        }
        self.file = self.work / "project.yaml"
        self.file.write_text(yaml.safe_dump(data), encoding="utf-8")
        self.cfg = ProjectLoader().load(self.file, env_file=False)

    def cli(self, *args: str) -> subprocess.CompletedProcess:
        """Một lệnh `skillops --project ...`, như người vận hành gõ."""
        cmd = [sys.executable, "-m", "skillops", "--project", str(self.file), *args]
        return subprocess.run(
            cmd, capture_output=True, text=True, timeout=600, check=False
        )

    def deploy(self, version: int, strategy: str) -> subprocess.CompletedProcess:
        """skillops deploy."""
        args = ("--skill", NAME, "--version", str(version), "--strategy", strategy)
        return self.cli("deploy", *args)

    @contextmanager
    def gateway(self) -> Iterator[None]:
        """Gateway chạy ở nền trong suốt khối `with`."""
        cmd = [sys.executable, "-m", "skillops", "--project", str(self.file), "gateway"]
        with open(self.work / "gateway.log", "wb") as out:
            with subprocess.Popen(cmd, stdout=out, stderr=out) as proc:
                try:
                    health = f"http://127.0.0.1:{PORT}/gateway/health"
                    wait(lambda: up(health), 60, "gateway")
                    yield
                finally:
                    proc.send_signal(signal.SIGINT)

    def state(self, agent_version: str = "1.0.0") -> Any:
        """Trạng thái nội bộ của nhóm (BE không thấy)."""
        return StateStore(self.cfg).skill(f"{NAME}@{agent_version}")

    def deploys(self) -> dict[int, dict[str, str]]:
        """Bản mới nhất của từng version."""
        rows = sorted(self.state().list_deploys(), key=lambda d: d["started_at"])
        return {int(d["version"]): d for d in rows}

    # ---------- BE ----------
    def target(self, agent_version: str = "1.0.0") -> Target:
        """Địa chỉ duy nhất BE biết."""
        url = f"http://127.0.0.1:{PORT}/{NAME}/{agent_version}"
        return Target(url, KEYS, ("urd-audit", agent_version))

    def spec(self, call_s: float = 0) -> CommandSpec:
        """Lệnh mẫu; call_s: mỗi lời gọi AI của lượt này mất bao lâu."""
        key = f"sk-cham-{call_s:g}" if call_s else "sk-nhanh"
        llm = {"model": "gia", "api_key": key, "base_url": self.ai.url}
        return CommandSpec({"urd": [self.urd], "srs": [self.srs]}, direct_llm=llm)

    def be(self, call_s: float = 0, agent_version: str = "1.0.0") -> Client:
        """BE giả."""
        return Client(self.target(agent_version), self.spec(call_s))

    def close(self) -> None:
        """Tắt mọi thứ đã bật, xoá key Redis của project."""
        self.cli("undeploy")
        self.project("1.0.0")
        self.cli("undeploy")
        client = redis.Redis.from_url(REDIS_URL)
        for key in client.scan_iter("skillops:kiem-thu-urd:*"):
            client.delete(key)
        self.ai.close()


def up(url: str) -> bool:
    """URL trả 200."""
    try:
        return httpx.get(url, timeout=3).status_code == 200
    except httpx.TransportError:
        return False


def wait(ready: Callable[[], Any], timeout: float, label: str) -> None:
    """Chờ điều kiện đúng."""
    deadline = time.monotonic() + timeout
    while not ready():
        if time.monotonic() > deadline:
            raise TimeoutError(f"chờ {label} quá {timeout:g}s")
        time.sleep(0.3)


def built_by(be: Client, run: Any) -> int:
    """Version MLflow đã chạy lượt này (promptVersion trong result)."""
    doc = be.platform.read_json(f"{run.command_id}/result")
    return int(doc["items"][0]["promptVersion"].rsplit("@", 1)[1])


class Scenarios:
    """S1–S12; mỗi kịch bản là một assert, trạng thái nối tiếp nhau."""

    def __init__(self, svc: Service) -> None:
        """svc: service đang chạy."""
        self.svc = svc
        self.failed = 0
        self.long = svc.be(call_s=45)  # lượt dài: khoảng 2–3 phút
        self.fast = svc.be()

    def check(self, code: str, title: str, ok: Any, detail: Any = "") -> None:
        """In một dòng kết quả."""
        self.failed += not ok
        print(f"{'PASS' if ok else 'FAIL'} {code} {title} {detail}", flush=True)

    def state_of(self, be: Client, task_id: str) -> str:
        """Trạng thái BE nhận từ GetTask, hoặc mã lỗi."""
        _, reply = be.rpc("GetTask", {"id": task_id})
        if "error" in reply:
            return str(reply["error"]["code"])
        return str(reply["result"]["status"]["state"]).removeprefix("TASK_STATE_")

    def conform(self, code: str, label: str) -> None:
        """Bộ kiểm hợp đồng vào gateway."""
        target, spec = self.svc.target(), self.svc.spec()
        results = Conformance(target, spec, self.svc.ai.set_delay).run()
        bad = [str(r) for r in results if not r.ok]
        done = f"{len(results) - len(bad)}/{len(results)} mục"
        self.check(code, f"bộ kiểm hợp đồng {label}", not bad, f"{done} {bad or ''}")

    def split(self, count: int) -> Counter:
        """Gửi `count` lượt mới, đếm bản đã chạy."""

        def one(_: int) -> int:
            """Một lượt; agent bận thì BE xếp hàng, gửi lại như nền tảng thật."""
            while True:
                params, reply = self.fast.send(self.fast.command())
                if "result" in reply:
                    run = self.fast.finish(params, reply["result"]["id"])
                    return built_by(self.fast, run)
                assert reply["error"]["code"] == -32005, reply
                time.sleep(0.5)

        with ThreadPoolExecutor(CAPACITY) as pool:
            return Counter(pool.map(one, range(count)))

    # ---------- kịch bản ----------
    def run(self, v1: int, v1b: int, broken: int, drifted: int) -> int:
        """Chạy hết; trả số kịch bản trượt."""
        svc = self.svc
        out = svc.deploy(v1, "bluegreen")
        self.check("S1", "deploy bản đầu, smoke đạt", out.returncode == 0, tail(out))
        self.conform("S1", "qua gateway")
        self.canary(v1, v1b)
        self.busy()
        self.rejected(v1b, broken, drifted)
        self.bluegreen_under_load(v1b)
        self.lost_build()
        self.new_agent_version(drifted)
        return self.failed

    def canary(self, v1: int, v1b: int) -> None:
        """S2–S5: canary trong lúc có task dài."""
        svc, be = self.svc, self.long
        card = httpx.get(f"{svc.target().url}/.well-known/agent-card.json").json()
        started = [be.start(be.command()) for _ in range(3)]
        result: list[Any] = []
        thread = threading.Thread(
            target=lambda: result.append(svc.deploy(v1b, "canary"))
        )
        thread.start()
        wait(lambda: svc.state().get_routing().canary, 120, "canary 50%")
        counts = self.split(60)
        share = counts[v1b] / 60
        ok = set(counts) == {v1, v1b} and 0.3 <= share <= 0.7
        self.check("S3", "canary 50% chia task mới", ok, f"{dict(counts)}")
        states = [self.state_of(be, t) for _, t in started]
        self.check("S4", "task cũ vẫn ở bản cũ lúc canary", set(states) == {"WORKING"})
        again = [be.rpc("SendMessage", p)[1]["result"]["id"] for p, _ in started]
        self.check("S4", "gửi lại messageId không tạo task mới", again == ids(started))
        during = httpx.get(f"{svc.target().url}/.well-known/agent-card.json").json()
        self.check("S2", "card không đổi trong lúc canary", during == card)
        thread.join()
        self.check("S2", "canary lên 100%", result[0].returncode == 0, tail(result[0]))
        after = httpx.get(f"{svc.target().url}/.well-known/agent-card.json").json()
        self.check("S2", "card, health không đổi sau khi chuyển", after == card)
        self.check("S2", "health UP", up(f"{svc.target().url}/health"))
        status = svc.deploys()[v1]["status"]
        states = [self.state_of(be, t) for _, t in started]
        ok = status == "draining" and set(states) <= {"WORKING", "COMPLETED"}
        self.check("S5", "bản cũ DRAINING, task cũ vẫn trả lời", ok, (status, states))
        self.check("S5", "task mới chỉ vào bản mới", set(self.split(8)) == {v1b})
        done = [be.finish(p, t) for p, t in started]
        ran = {built_by(be, r) for r in done if r.state == "COMPLETED"}
        ok = [r.state for r in done] == ["COMPLETED"] * 3 and ran == {v1}
        self.check("S4", "task cũ chạy xong trên bản cũ", ok, ran)

        def reaped() -> bool:
            """Bản cũ đã tắt sau lệnh status."""
            svc.cli("status")
            return svc.deploys()[v1]["status"] == "stopped"

        try:
            wait(reaped, 40, "reap")
            self.check("S5", "hết task thì bản cũ được tắt", True)
        except TimeoutError as e:
            self.check("S5", "hết task thì bản cũ được tắt", False, e)

    def busy(self) -> None:
        """S6: quá sức chứa."""
        be = self.long
        replies = [be.send(be.command())[1] for _ in range(CAPACITY + 1)]
        codes = [(r.get("error") or {}).get("code") for r in replies]
        ok = codes == [None] * CAPACITY + [-32005]
        self.check("S6", "quá sức chứa trả -32005", ok, codes)
        for r in replies[:CAPACITY]:
            be.rpc("CancelTask", {"id": r["result"]["id"]})
        time.sleep(1)

    def rejected(self, v1b: int, broken: int, drifted: int) -> None:
        """S8, S10: bản hỏng / lệch khai báo không bao giờ nhận task."""
        out = self.svc.deploy(broken, "canary")
        self.check("S8", "bản hỏng bị từ chối", out.returncode != 0, tail(out))
        self.check("S8", "bản cũ vẫn nhận 100%", set(self.split(4)) == {v1b})
        out = self.svc.deploy(drifted, "bluegreen")
        ok = out.returncode != 0 and "agent_version" in out.stdout + out.stderr
        self.check("S10", "khai báo lệch bị từ chối", ok, tail(out))
        self.check("S10", "bản cũ vẫn nhận 100%", set(self.split(4)) == {v1b})

    def bluegreen_under_load(self, v1b: int) -> None:
        """S9, S12: rollback blue-green trong lúc BE giao task liên tục."""
        be = self.svc.be(call_s=3)
        sent: list[tuple[dict[str, Any], str]] = []
        stop = threading.Event()

        def feed() -> None:
            """BE giao việc liên tục, gặp -32005 thì chờ."""
            while not stop.is_set():
                params, reply = be.send(be.command())
                if "result" in reply:
                    sent.append((params, reply["result"]["id"]))
                time.sleep(0.2)

        feeder = threading.Thread(target=feed)
        feeder.start()
        out = self.svc.cli("rollback", "--skill", NAME, "--strategy", "bluegreen")
        time.sleep(3)
        stop.set()
        feeder.join()
        self.check("S9", "rollback về bản trước", out.returncode == 0, tail(out))
        self.check("S9", "task mới về bản trước", v1b not in self.split(4))
        lost = []
        for params, task_id in sent:
            try:
                if be.finish(params, task_id).state != "COMPLETED":
                    lost.append(task_id)
            except TimeoutError:
                lost.append(task_id)
        title = "không mất task nào khi chuyển bản dưới tải"
        self.check("S12", title, not lost, f"{len(lost)}/{len(sent)} task mất")
        be.close()

    def lost_build(self) -> None:
        """S7: tiến trình giữ task bị kill."""
        be = self.long
        _, task_id = be.start(be.command())
        stable = self.svc.state().get_routing().stable
        pid = int(self.svc.state().get_deploy(stable.deploy_id)["pid"])
        os.kill(pid, signal.SIGKILL)
        time.sleep(1)
        got = self.state_of(be, task_id)
        self.check("S7", "mất bản giữ task: GetTask trả -32001", got == "-32001", got)
        params = be.platform.send_params(be.command())
        call = {"jsonrpc": "2.0", "id": "be-7", "method": "SendMessage"}
        _, reply = be.post({**call, "params": params})
        code = (reply.get("error") or {}).get("code")
        self.check("S7", "không còn bản nào: -32005", code == -32005, code)
        ok = reply["id"] == "be-7"
        self.check("S7", "lỗi bận trả lại id của BE", ok, reply["id"])
        version = int(self.svc.state().get_deploy(stable.deploy_id)["version"])
        out = self.svc.deploy(version, "bluegreen")
        ok = out.returncode == 0 and set(self.split(2)) == {version}
        self.check("S7", "deploy lại thì chạy tiếp", ok, tail(out))

    def new_agent_version(self, drifted: int) -> None:
        """S11: đổi khai báo kèm tăng agent_version -> agent thứ hai, địa chỉ riêng."""
        self.svc.project("1.1.0")
        out = self.svc.deploy(drifted, "bluegreen")
        self.check(
            "S11", "agent_version 1.1.0 deploy được", out.returncode == 0, tail(out)
        )
        new = self.svc.be(agent_version="1.1.0")
        ok = built_by(new, new.run(new.command())) == drifted
        self.check("S11", "địa chỉ /1.1.0/ chạy bản mới", ok)
        new.close()
        self.check("S11", "địa chỉ /1.0.0/ vẫn chạy", drifted not in self.split(2))


def ids(started: list[tuple[dict[str, Any], str]]) -> list[str]:
    """Task id của các lượt đã gửi."""
    return [task_id for _, task_id in started]


def tail(out: subprocess.CompletedProcess) -> str:
    """`message` của lệnh deploy, hoặc dòng lỗi cuối."""
    try:
        return str(yaml.safe_load(out.stdout)["message"])[:200]
    except (yaml.YAMLError, KeyError, TypeError):
        lines = (out.stdout + out.stderr).strip().splitlines()
        return lines[-1][:200] if lines else ""


def replace_in(name: str, old: str, new: str) -> Callable[[Path], None]:
    """Hàm sửa một tệp của skill; không thấy chuỗi cũ là lỗi."""

    def edit(folder: Path) -> None:
        """Thay đúng một chỗ."""
        path = folder / name
        text = path.read_text(encoding="utf-8")
        assert old in text, f"{name} không có {old!r}"
        path.write_text(text.replace(old, new, 1), encoding="utf-8")

    return edit


def main() -> int:
    """Dựng service, chạy kịch bản, dọn dẹp."""
    from dotenv import find_dotenv, load_dotenv

    load_dotenv(find_dotenv(usecwd=True))
    os.environ.setdefault("MLFLOW_TRACKING_URI", "http://localhost:5001")
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    work = Path(tempfile.mkdtemp(prefix="urd-service-"))
    print(f"Thư mục chạy (log gateway, log agent): {work}", flush=True)
    svc = Service(work)
    agent = "scripts/urd_audit_agent.py"
    card = "a2a/agent-card.yaml"
    try:
        versions = (
            svc.variant("v1", lambda folder: None),
            svc.variant(
                "v1b", replace_in("SKILL.md", "# URD Audit", "# URD Audit (b)")
            ),
            svc.variant(
                "hong", replace_in(agent, "serialize_progress(ctx)\n", "1 / 0\n")
            ),
            svc.variant("lech", replace_in(card, "maxMb: 50", "maxMb: 40")),
        )
        with svc.gateway():
            failed = Scenarios(svc).run(*versions)
    finally:
        svc.close()
    print(f"{'ĐẠT' if not failed else f'TRƯỢT {failed} mục'}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
