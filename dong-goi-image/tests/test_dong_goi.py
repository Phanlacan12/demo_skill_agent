"""dong-goi-image: agent chạy từ bundle (không MLflow, gateway) vẫn là agent BE thấy.

Chạy từ gốc repo: `pytest dong-goi-image/tests` (pythonpath của pyproject có sẵn tests/
và
examples/tham-dinh-urd/kiem-thu cho fakes, fake_anthropic, tao_mau).

- xuat_skill.export + BundleRegistry: đúng version, digest, tag agent; bỏ cache; bản
chưa eval bị từ chối.
- Bộ kiểm hợp đồng A2A (skillops.a2a.conformance, A0–A4, ERR, P3, E1, E2, B5) chạy vào
app
  của chay_agent.py đặt sau một proxy bỏ tiền tố /<skill>/<agentVersion> như Ingress.
- Card qua gateway (GatewayApp + fakeredis) và card của bản image giống hệt nhau.
- Công cụ kiem_ket_noi: mức `nhanh` PASS khi đúng, FAIL đúng mục khi sai khoá / sai
PUBLIC_URL.
- Nền tảng giả của mức `day-du` giao kho bằng cloneUrl + PAT qua git http-backend.
"""

import base64
import importlib
import json
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest
import uvicorn
import yaml
from fake_anthropic import FakeAnthropic
from fakes import FakeRegistry, VersionFactory
from fastapi import FastAPI, Request, Response

from skillops.a2a.conformance import Conformance, Target
from skillops.a2a.envelope import generate_keypair
from skillops.a2a.factory import DeploymentApp
from skillops.a2a.testing import CommandSpec
from skillops.config import AGENT_TAG, AgentConfig, SkillConfig
from skillops.deploy.gateway import Gateway, GatewayApp
from skillops.deploy.project import ProjectLoader
from skillops.deploy.runtime import DeployRuntime
from skillops.deploy.state import DeployStatus, StateStore
from skillops.service import SkillService
from skillops.utils import ConfigSingleton

HERE = Path(__file__).resolve().parents[1]
ROOT = HERE.parent
# các module của thư mục độc lập này (không nằm trong pythonpath của repo)
sys.path[:0] = [str(HERE), str(HERE / "kiem-tra")]
chay_agent = importlib.import_module("chay_agent")
kiem_ket_noi = importlib.import_module("kiem_ket_noi")
xuat_skill = importlib.import_module("xuat_skill")
NenTangMo = importlib.import_module("nen_tang").NenTangMo

for name in ("docx", "openpyxl", "spylls"):
    pytest.importorskip(name)

SKILL_SRC = ROOT / "examples/tham-dinh-urd/phat-trien-skill/skills/v1/urd-audit"
NAME, AGENT_VERSION = "urd-audit", "0.1.1"
PREFIX = f"/{NAME}/{AGENT_VERSION}"
KEYS = ("khoa-hien-hanh-" + "a" * 32, "khoa-dang-xoay-" + "b" * 32)
MODEL = "claude-sonnet-5-5"
AGENT = AgentConfig(
    cls="scripts/urd_audit_agent.py:UrdAuditAgent",
    model="claude-cli:sonnet",
    options={"subagents": 2, "cache_dir": ".llm_cache"},
)


def free_port():
    """Cổng trống trên 127.0.0.1."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Servers:
    """App FastAPI chạy bằng uvicorn ở luồng nền."""

    def __init__(self):
        """Chưa có server nào."""
        self.running = []

    def serve(self, app, port, health="/health"):
        """Bật app, chờ health trả 200; trả địa chỉ gốc."""
        server = uvicorn.Server(
            uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
        )
        threading.Thread(target=server.run, daemon=True).start()
        self.running.append(server)
        url = f"http://127.0.0.1:{port}"
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                if httpx.get(url + health).status_code == 200:
                    return url
            except httpx.TransportError:
                pass
            time.sleep(0.1)
        raise TimeoutError(url + health)

    def stop(self):
        """Tắt hết."""
        for server in self.running:
            server.should_exit = True


def prefix_proxy(upstream, prefix):
    """Proxy giống Ingress: `/<skill>/<ver>/(.*)` -> upstream `/$1`, giữ khoá, thân."""
    app = FastAPI()
    client = httpx.AsyncClient(timeout=60)

    @app.api_route(prefix + "/{rest:path}", methods=["GET", "POST"])
    async def forward(rest: str, request: Request):
        """Chuyển tiếp một request."""
        headers = {
            k: v
            for k, v in request.headers.items()
            if k.lower() in ("x-api-key", "content-type")
        }
        r = await client.request(
            request.method,
            f"{upstream}/{rest}",
            content=await request.body(),
            headers=headers,
        )
        return Response(
            r.content, r.status_code, media_type=r.headers.get("content-type")
        )

    return app


@pytest.fixture
def servers():
    """Bộ chạy server của test."""
    s = Servers()
    yield s
    s.stop()


@pytest.fixture
def provider():
    """Nhà cung cấp AI giả."""
    p = FakeAnthropic().start()
    yield p
    p.close()


@pytest.fixture
def urd_spec(tmp_path, provider):
    """Lệnh mẫu URD + SRS bịa, directLlm trỏ nhà cung cấp giả."""
    from tao_mau import make

    urd, srs = make(tmp_path / "mau")
    llm = {"model": MODEL, "api_key": "sk-ant-thu", "base_url": provider.url}
    return CommandSpec({"urd": [urd], "srs": [srs]}, direct_llm=llm)


@pytest.fixture
def bundle(tmp_path):
    """Bundle xuất bằng xuat_skill.export từ một registry giả (không MLflow)."""
    registry = FakeRegistry(
        [
            VersionFactory.make(
                3,
                {AGENT_TAG: AGENT.to_tag(), "skill_version": "1.0.0"},
                digest="d1" * 32,
            )
        ],
        alias_version=3,
        pull_dir=SKILL_SRC,
        skill=SkillConfig(NAME),
    )
    out = tmp_path / "build" / NAME
    xuat_skill.export(
        NAME, None, out, HERE / "agents" / f"{NAME}.yaml", registry=registry
    )
    return out


@pytest.fixture
def make_project(tmp_path):
    """Project một agent như agents/urd-audit.yaml; llm direct để kiểm cả B5."""
    key = tmp_path / "agent-llm.pem"
    key.write_bytes(generate_keypair()[0])

    def make(public_url, keys=KEYS):
        """Ghi project.yaml, trả đường dẫn."""
        a2a = {
            "agent_code": NAME,
            "agent_version": AGENT_VERSION,
            "max_active_tasks": 1,
            "api_keys": list(keys),
            "private_key_file": str(key),
            "llm": "direct",
        }
        data = {
            "project": "image-thu",
            "redis_url": "redis://127.0.0.1:9/0",
            "gateway": {
                "host": "127.0.0.1",
                "port": free_port(),
                "public_url": public_url,
            },
            "skills": {NAME: {"a2a": a2a}},
            "log": {"level": "WARNING"},
        }
        path = tmp_path / f"project-{free_port()}.yaml"
        path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
        return path

    return make


@pytest.fixture
def no_mlflow(monkeypatch):
    """Chạm tới MLflow là trượt test: bản image không được cần MLflow."""
    import skillops.registry

    def refuse(*_a, **_k):
        raise AssertionError("bản image không được gọi MLflow")

    monkeypatch.setattr(skillops.registry.SkillRegistry, "__init__", refuse)


def image_agent(servers, project_file, bundle_dir):
    """App của chay_agent.py (mỗi lần như một tiến trình mới); trả địa chỉ gốc."""
    ConfigSingleton.reset_all()  # mỗi agent là một tiến trình riêng khi chạy thật
    app = chay_agent.build_app(project_file, NAME, bundle_dir)
    backend = servers.serve(app, free_port())
    return backend


def serve_proxied(servers, make_project, bundle):
    """Agent image + proxy kiểu Ingress, PUBLIC_URL = địa chỉ proxy."""
    proxy_port = free_port()
    public = f"http://127.0.0.1:{proxy_port}"
    backend = image_agent(servers, make_project(public), bundle)
    servers.serve(prefix_proxy(backend, PREFIX), proxy_port, PREFIX + "/health")
    return public + PREFIX


# ---------- bundle ----------
def test_export_writes_bundle(bundle):
    """bundle.json đúng version, digest, tag agent; skill được chép."""
    meta = json.loads((bundle / "bundle.json").read_text(encoding="utf-8"))
    assert (meta["name"], meta["version"], meta["digest"]) == (NAME, 3, "d1" * 32)
    assert (meta["agent_code"], meta["agent_version"]) == (NAME, AGENT_VERSION)
    assert meta["tags"][AGENT_TAG] == AGENT.to_tag()
    assert (bundle / "skill" / "SKILL.md").is_file()
    assert (bundle / "skill" / "a2a" / "agent-card.yaml").is_file()


def test_export_refuses_version_without_agent_tag(tmp_path):
    """Bản chưa eval chính thức (thiếu tag agent) không được đóng."""
    registry = FakeRegistry(
        [VersionFactory.make(4, {})], alias_version=4, pull_dir=SKILL_SRC
    )
    with pytest.raises(SystemExit, match="chưa eval"):
        xuat_skill.export(
            NAME,
            None,
            tmp_path / "out",
            HERE / "agents" / f"{NAME}.yaml",
            registry=registry,
        )


def test_bundle_registry_pins_and_drops_cache(bundle):
    """Chỉ có bản đã đóng; bỏ tuỳ chọn cache (không lưu tài liệu khách hàng)."""
    reg = chay_agent.BundleRegistry(bundle, SkillConfig(NAME))
    sv = reg.get_by_alias()
    assert (sv.version, sv.digest) == (3, "d1" * 32)
    options = json.loads(sv.tags[AGENT_TAG])["options"]
    assert options == {"subagents": 2}
    assert reg.pull(3) == bundle / "skill"
    with pytest.raises(LookupError):
        reg.get(2)
    with pytest.raises(RuntimeError, match="project cần"):
        chay_agent.BundleRegistry(bundle, SkillConfig("doc-audit"))


def test_main_requires_public_url(monkeypatch, capsys):
    """Thiếu PUBLIC_URL thì không chạy: card trỏ sai là BE không gọi được."""
    monkeypatch.delenv("PUBLIC_URL", raising=False)
    assert (
        chay_agent.main(["--project", "p.yaml", "--skill", NAME, "--bundle", "b"]) == 2
    )
    assert "PUBLIC_URL" in capsys.readouterr().err


# ---------- BE thấy cùng một agent ----------
def test_conformance_behind_ingress_like_proxy(
    servers, make_project, bundle, urd_spec, provider, no_mlflow
):
    """Bộ kiểm hợp đồng BE qua hết: agent từ bundle, không MLflow, không gateway."""
    url = serve_proxied(servers, make_project, bundle)
    results = Conformance(
        Target(url, KEYS, (NAME, AGENT_VERSION)), urd_spec, provider.set_delay
    ).run()
    table = "\n".join(map(str, results))
    print(table)
    assert all(r.ok for r in results), "\n" + table
    assert {r.code for r in results} >= {
        "A0",
        "A1",
        "A2",
        "A3",
        "A4",
        "ERR",
        "P3",
        "E1",
        "E2",
        "B5",
    }


def test_card_same_as_through_gateway(servers, make_project, bundle):
    """Cùng bundle, PUBLIC_URL, khoá: card qua gateway và card của image giống hệt."""
    import fakeredis

    image_url = serve_proxied(servers, make_project, bundle)
    public = image_url.removesuffix(PREFIX)
    project = ProjectLoader().load(make_project(public), env_file=False)
    store = StateStore(project, client=fakeredis.FakeRedis(decode_responses=True))
    group = project.group(NAME)
    state = store.skill(group)
    store.register(group)
    cfg = project.serve_config(NAME)
    meta = json.loads((bundle / "bundle.json").read_text(encoding="utf-8"))
    version = VersionFactory.make(3, meta["tags"], digest=meta["digest"])
    ConfigSingleton.reset_all()
    registry = FakeRegistry([version], pull_dir=bundle / "skill", skill=cfg.skill)
    app = DeploymentApp(
        cfg,
        SkillService(cfg, registry, DeployRuntime(pin_version=3, deployment_id="v3-a")),
    )
    build_url = servers.serve(app.build(), free_port())
    state.put_deploy("v3-a", version=3, url=build_url, port=0, status=DeployStatus.LIVE)
    state.set_stable("v3-a", build_url, 3)
    state.front.set_card(app.card.raw)
    gw_port = free_port()
    gateway = Gateway(project, state=store, http=httpx.Client(timeout=30))
    gw = servers.serve(
        GatewayApp(project, gateway).build(), gw_port, PREFIX + "/health"
    )
    assert kiem_ket_noi.get_card(gw + PREFIX) == kiem_ket_noi.get_card(image_url)


# ---------- công cụ kiem_ket_noi ----------
def run_tool(argv, capsys):
    """Chạy kiem_ket_noi.main; trả (mã thoát, bảng in ra)."""
    code = kiem_ket_noi.main(argv)
    return code, capsys.readouterr().out


def test_tool_nhanh_passes(servers, make_project, bundle, capsys):
    """Mức nhanh: mọi mục PASS khi Ingress, PUBLIC_URL, khoá đều đúng."""
    url = serve_proxied(servers, make_project, bundle)
    code, out = run_tool(
        [
            "nhanh",
            "--url",
            url,
            "--key",
            KEYS[0],
            "--key-cu",
            KEYS[1],
            "--so-sanh",
            url,
        ],
        capsys,
    )
    assert code == 0, out
    for mark in (
        "PASS A0",
        "PASS A1",
        "PASS BE19",
        "PASS ERR ",
        "PASS ERR-KEY",
        "PASS SO-SANH",
    ):
        assert mark in out, out


def test_tool_nhanh_wrong_key_and_url(servers, make_project, bundle, capsys):
    """Khoá BE không có trong Secret -> FAIL ERR-KEY; PUBLIC_URL sai -> FAIL A1."""
    proxy_port = free_port()
    backend = image_agent(servers, make_project("https://sai.vi-du"), bundle)
    servers.serve(prefix_proxy(backend, PREFIX), proxy_port, PREFIX + "/health")
    url = f"http://127.0.0.1:{proxy_port}{PREFIX}"
    code, out = run_tool(
        ["nhanh", "--url", url, "--key", "khoa-be-khong-co-" + "c" * 32], capsys
    )
    assert code == 1
    assert "FAIL A1" in out and "PUBLIC_URL" in out
    assert "FAIL ERR-KEY" in out


def test_be19_flags_upload_access():
    """Card có repo.access upload (BE 1.9.0 từ chối) bị phát hiện."""
    card = {
        "capabilities": {
            "extensions": [
                {
                    "params": {
                        "declaration": {
                            "inputs": [{"repo": {"access": ["pat", "upload"]}}]
                        }
                    }
                }
            ]
        }
    }
    assert kiem_ket_noi.repo_access(card) - kiem_ket_noi.BE_REPO_ACCESS == {"upload"}


@pytest.mark.skipif(shutil.which("git") is None, reason="máy không có git")
def test_platform_serves_repo_by_clone_url_and_pat(tmp_path):
    """Nền tảng giả của day-du: clone được bằng cloneUrl + PAT, PAT được ghi nhận."""
    src = tmp_path / "code"
    (src / "src").mkdir(parents=True)
    (src / "src" / "a.js").write_text("function luuHoSo() {}\n", encoding="utf-8")
    platform = NenTangMo(bind="127.0.0.1", advertise="127.0.0.1")
    try:
        repo = platform.repositories({}, {"ho-so": src})[0]
        assert repo["credential"]["kind"] == "pat" and repo["cloneUrl"].endswith(
            "/git/ho-so.git"
        )
        basic = base64.b64encode(
            f"oauth2:{repo['credential']['secret']}".encode()
        ).decode()
        target = tmp_path / "clone"
        subprocess.run(["git", "init", "-q", str(target)], check=True)
        git = [
            "git",
            "-C",
            str(target),
            "-c",
            f"http.extraHeader=Authorization: Basic {basic}",
        ]
        subprocess.run(
            [
                *git,
                "fetch",
                "-q",
                "--depth",
                "1",
                "--filter=blob:none",
                repo["cloneUrl"],
                repo["commitV2"],
            ],
            check=True,
            capture_output=True,
            timeout=60,
        )
        subprocess.run(
            [*git, "checkout", "-q", "FETCH_HEAD"],
            check=True,
            capture_output=True,
            timeout=60,
        )
        assert (
            (target / "src" / "a.js")
            .read_text(encoding="utf-8")
            .startswith("function luuHoSo")
        )
        assert platform.git_auth_ok() is True
    finally:
        platform.close()


# ---------- llm: direct (API key do BE gửi trong từng lệnh) ----------
@pytest.mark.parametrize(
    "skill", ["doc-audit", "sizing-audit", "urd-audit", "doi-soat-yeu-cau"]
)
def test_agents_default_to_direct(skill, monkeypatch):
    """Mặc định llm: direct (BE gửi API key); A2A_LLM_MODE=agent đổi được."""
    path = HERE / "agents" / f"{skill}.yaml"
    monkeypatch.delenv("A2A_LLM_MODE", raising=False)
    assert ProjectLoader().load(path, env_file=False).serve_config(skill).a2a.llm == (
        "direct"
    )
    monkeypatch.setenv("A2A_LLM_MODE", "agent")
    assert ProjectLoader().load(path, env_file=False).serve_config(skill).a2a.llm == (
        "agent"
    )


def test_tool_day_du_sends_be_key(
    servers, make_project, bundle, provider, tmp_path, capsys, monkeypatch
):
    """day-du đóng vai BE: khoá AI trong directLlm; agent dùng đúng khoá đó."""
    from tao_mau import make

    mau = tmp_path / "mau-urd"
    make(mau)
    (mau / "lenh.yaml").write_text(
        "inputs:\n  urd: [urd.docx]\n  srs: [srs.docx]\n"
        "options: {loai-spdv: moi, san-pham: VNPT Mẫu, phien-ban: 1.0.0}\n",
        encoding="utf-8",
    )
    url = serve_proxied(servers, make_project, bundle)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-khoa-cua-be")
    argv = ["day-du", "--url", url, "--key", KEYS[0], "--mau", str(mau)]
    argv += ["--advertise", "127.0.0.1", "--llm", "direct", "--timeout", "120"]
    argv += [
        "--provider",
        "anthropic_api",
        "--model",
        MODEL,
        "--base-url",
        provider.url,
    ]
    code, out = run_tool(argv, capsys)
    assert code == 0, out
    for mark in ("PASS B5", "PASS A2", "PASS A3", "PASS P3", "PASS E2"):
        assert mark in out, out
    assert {r["key"] for r in provider.requests} == {"sk-ant-khoa-cua-be"}


def test_conformance_nodeport_style(servers, make_project, bundle, urd_spec, provider):
    """Mở thẳng (NodePort, không Ingress): BE gọi <ip:port>/<code>/<ver>/..., agent tự
    bỏ tiền tố; bộ kiểm hợp đồng BE vẫn qua hết, /health ở gốc vẫn trả lời (probe)."""
    port = free_port()
    public = f"http://127.0.0.1:{port}"
    ConfigSingleton.reset_all()
    app = chay_agent.build_app(make_project(public), NAME, bundle)
    servers.serve(app, port, PREFIX + "/health")
    assert httpx.get(public + "/health").json()["status"] == "UP"
    target = Target(public + PREFIX, KEYS, (NAME, AGENT_VERSION))
    results = Conformance(target, urd_spec, provider.set_delay).run()
    table = "\n".join(map(str, results))
    assert all(r.ok for r in results), "\n" + table
