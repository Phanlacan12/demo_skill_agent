"""SkillService, SkillAPI base, ClassifyAPI của ví dụ và CLI.

Registry giả trả về thư mục skill v3 trên máy, không gọi MLflow.
"""

import textwrap
import time

import pytest
from classify_api import ClassifyAPI
from conftest import CONFIG
from fakes import FakeEvaluator, FakeRegistry, VersionFactory
from fastapi import APIRouter
from fastapi.testclient import TestClient
from pydantic import BaseModel

from skillops.api import SkillAPI, SkillAPIFactory
from skillops.cli import SkillOpsCLI
from skillops.config import ConfigLoader
from skillops.deploy.runtime import DeployRuntime
from skillops.evaluation import Gate
from skillops.pipeline import SkillOps
from skillops.service import SkillService

TEXT = "Báo cáo sự cố phần mềm eOffice không gửi được văn bản"
UNIT = "Phòng Kỹ thuật - CNTT"


class Question(BaseModel):
    """Body riêng của MyAPI."""

    cau_hoi: str


class OtherField(BaseModel):
    """Body thiếu trường input của config."""

    khac: str


class MyAPI(SkillAPI):
    """API tùy biến dùng mọi hook."""

    invoke_path = "/v2/hoi"
    request_model = Question
    response_model = None
    events: list[str] = []

    def to_input(self, req):
        """Lấy câu hỏi."""
        return req.cau_hoi

    def to_response(self, result):
        """Chỉ trả đơn vị."""
        return {"tra_loi": result["output"]["don_vi"]}

    def extra_routes(self, router: APIRouter) -> None:
        """Thêm GET /ping."""
        router.add_api_route("/ping", lambda: {"ok": True}, methods=["GET"])

    def on_startup(self):
        """Ghi sự kiện khởi động."""
        self.events.append("start")

    def on_shutdown(self):
        """Ghi sự kiện dừng."""
        self.events.append("stop")


@pytest.fixture
def registry(skill_dir):
    """Registry giả có version 3 đang mang @prod."""
    v3 = VersionFactory.make(3, {"skill_version": "3"}, status="active")
    return FakeRegistry([v3], alias_version=3, pull_dir=skill_dir)


@pytest.fixture
def service(cfg, registry):
    """SkillService dùng registry giả."""
    return SkillService(cfg, registry=registry)


# ---------- SkillService ----------
def test_reload_without_prod_alias_fails(cfg):
    """Chưa có version nào mang alias -> RuntimeError."""
    with pytest.raises(RuntimeError, match="Chưa có version nào"):
        SkillService(cfg, registry=FakeRegistry()).reload()


def test_reload_and_info(service, registry):
    """reload pull bản @prod; info mô tả bản đang phục vụ."""
    loaded = service.reload()
    assert loaded.version == 3 and loaded.skill_version == "3"
    assert registry.calls == [("pull", 3)]
    assert service.info() == {
        "skill": "skills:/phan-loai-van-ban@prod",
        "tracking_uri": "http://127.0.0.1:9",
        "version": 3,
        "skill_version": "3",
        "digest": "abc123def4567890",
        "pinned": False,
        "deployment_id": None,
    }


@pytest.fixture
def pinned_service(cfg, registry, project, store):
    """Tiến trình do `skillops deploy` dựng: ghim v2, alias @prod vẫn trỏ v3.

    Heartbeat gửi vào Redis của project (giả) theo tiền tố của skill.
    """
    registry.versions[2] = VersionFactory.make(
        2, {"skill_version": "2"}, status="deprecated"
    )
    runtime = DeployRuntime(
        pin_version=2,
        deployment_id="v2-abc",
        state_url=project.redis_url,
        state_prefix=store.prefix,
    )
    return SkillService(cfg, registry=registry, runtime=runtime)


def test_runtime_from_env():
    """DeployRuntime đọc / ghi đúng biến môi trường."""
    rt = DeployRuntime(4, "v4-x", "redis://r:6379/0", "skillops:p:s:")
    env = rt.as_env()
    assert env == {
        "SKILLOPS_PIN_VERSION": "4",
        "SKILLOPS_DEPLOYMENT_ID": "v4-x",
        "SKILLOPS_STATE_URL": "redis://r:6379/0",
        "SKILLOPS_STATE_PREFIX": "skillops:p:s:",
    }
    assert DeployRuntime.from_env(env) == rt and rt.heartbeat
    assert DeployRuntime.from_env({}) == DeployRuntime()
    assert not DeployRuntime().pinned and not DeployRuntime().as_env()
    assert not DeployRuntime(4, "v4-x").heartbeat  # thiếu Redis: không heartbeat


def test_pinned_version_ignores_alias(pinned_service, registry):
    """Tiến trình ghim version pull đúng version đó, không theo alias."""
    loaded = pinned_service.reload()
    assert loaded.version == 2 and registry.calls == [("pull", 2)]
    info = pinned_service.info()
    assert info["skill"] == "skills:/phan-loai-van-ban/2"
    assert info["pinned"] is True and info["deployment_id"] == "v2-abc"


def test_pinned_api_refuses_reload_and_sends_heartbeat(cfg, pinned_service, store):
    """API ghim version: /admin/reload trả 409, heartbeat vào Redis khi khởi động."""
    with TestClient(ClassifyAPI(cfg, pinned_service).build()) as c:
        assert c.post("/admin/reload").status_code == 409
        health = c.get("/health").json()
        assert health["version"] == 2 and health["deployment_id"] == "v2-abc"
        for _ in range(50):  # task nền gửi heartbeat ngay khi khởi động
            if store.traffic.last_heartbeat("v2-abc"):
                break
            time.sleep(0.02)
        assert store.traffic.last_heartbeat("v2-abc")


def test_smoke_request_uses_input_field(cfg):
    """Body smoke test mặc định: {eval.input_field: text}."""
    assert ClassifyAPI.smoke_request(cfg, "x") == {"text": "x"}


def test_current_loads_lazily_once(service, registry):
    """current nạp lần đầu, các lần sau dùng lại."""
    first = service.current
    assert service.current is first
    assert registry.calls == [("pull", 3)]


def test_invoke(service):
    """invoke trả output JSON, câu trả lời gốc và version."""
    out = service.invoke(TEXT)
    assert out["output"]["don_vi"] == UNIT
    assert out["skill_version"] == 3 and out["valid_json"] is True and out["raw"]


# ---------- SkillAPI gốc ----------
def test_base_api_routes(cfg, service, registry):
    """/health, /v1/invoke, /admin/reload và header X-Request-ID."""
    base_cfg = cfg.with_overrides(api={"cls": None})
    assert SkillAPIFactory().load_class(base_cfg) is SkillAPI
    service.cfg = base_cfg
    with TestClient(SkillAPI(base_cfg, service).build()) as c:  # lifespan -> reload
        assert c.get("/health").json()["version"] == 3
        body = c.post("/v1/invoke", json={"text": TEXT}).json()
        assert body["output"]["don_vi"] == UNIT and body["skill_version"] == 3
        assert c.post("/v1/invoke", json={}).status_code == 422
        assert c.post("/admin/reload").status_code == 200
        r = c.get("/health", headers={"X-Request-ID": "abc"})
        assert r.headers["X-Request-ID"] == "abc"
        assert len(c.get("/health").headers["X-Request-ID"]) == 12
    assert registry.calls.count(("pull", 3)) == 2  # lifespan + reload


def test_request_field_follows_input_field(cfg, service):
    """Body mặc định có đúng một trường tên eval.input_field."""
    api = SkillAPI(cfg.with_overrides(eval={"input_field": "noi_dung"}), service)
    with TestClient(api.build()) as c:
        assert c.post("/v1/invoke", json={"text": TEXT}).status_code == 422
        assert c.post("/v1/invoke", json={"noi_dung": TEXT}).status_code == 200


# ---------- mở rộng SkillAPI ----------
def test_subclass_hooks(cfg, service):
    """Các hook đổi route, body, response, thêm route, chạy khi start/stop."""
    MyAPI.events = []
    with TestClient(MyAPI(cfg, service).build()) as c:
        r = c.post("/v2/hoi", json={"cau_hoi": TEXT})
        assert r.json() == {"tra_loi": UNIT}
        assert c.get("/ping").json() == {"ok": True}
        assert c.get("/health").status_code == 200  # route base vẫn còn
        assert c.post("/v1/invoke", json={"text": TEXT}).status_code == 404
    assert MyAPI.events == ["start", "stop"]


@pytest.mark.parametrize("path", ["/health", "/admin/reload", "/v1/invoke"])
def test_extra_routes_cannot_shadow_base(cfg, service, path):
    """Route riêng trùng route base -> ValueError khi build."""

    def extra_routes(_self, router):
        """Thêm route trùng route base."""
        router.add_api_route(path, lambda: {}, methods=["GET"])

    bad = type("Shadow", (SkillAPI,), {"extra_routes": extra_routes})
    with pytest.raises(ValueError, match="trùng route base"):
        bad(cfg, service).build()


def test_invoke_path_cannot_be_base_route(cfg, service):
    """invoke_path trùng route base -> ValueError."""
    bad = type("BadPath", (SkillAPI,), {"invoke_path": "/health"})
    with pytest.raises(ValueError, match="invoke_path"):
        bad(cfg, service).build()


@pytest.mark.parametrize("name", ["build", "_lifespan", "_health", "_base_routes"])
def test_cannot_override_base(name):
    """Lớp con ghi đè phần base -> TypeError ngay khi định nghĩa lớp."""
    with pytest.raises(TypeError, match="không được ghi đè"):
        type("Override", (SkillAPI,), {name: lambda self: None})


def test_request_model_must_have_input_field(cfg, service):
    """request_model thiếu trường input của config -> ValueError."""
    bad = type("BadBody", (SkillAPI,), {"request_model": OtherField})
    with pytest.raises(ValueError, match="thiếu trường 'text'"):
        bad(cfg, service).build()


def test_api_is_singleton_per_class(cfg, service):
    """Mỗi lớp API một instance theo config."""
    api = SkillAPI(cfg, service)
    assert SkillAPI() is api
    with pytest.raises(RuntimeError, match="config khác"):
        SkillAPI(cfg.with_overrides(skill={"alias": "staging"}))


# ---------- ClassifyAPI của ví dụ ----------
@pytest.fixture
def client(cfg, service):
    """Client của API lớp trong api.class của ví dụ."""
    api_cls = SkillAPIFactory().load_class(cfg)
    with TestClient(api_cls(cfg, service).build()) as c:
        yield c


def test_example_api_class(cfg):
    """api.class của ví dụ là ClassifyAPI."""
    assert SkillAPIFactory().load_class(cfg) is ClassifyAPI


def test_classify_endpoint(client):
    """/v1/classify trả don_vi, ly_do, skill_version."""
    r = client.post("/v1/classify", json={"text": TEXT})
    assert r.status_code == 200
    assert r.json() == {"don_vi": UNIT, "ly_do": "sự cố, phần mềm", "skill_version": 3}


def test_classify_validates_body(client):
    """Thiếu text -> 422."""
    assert client.post("/v1/classify", json={}).status_code == 422


def test_classify_keeps_base_routes(client):
    """Route base vẫn có ở API của ví dụ."""
    assert client.get("/health").json()["version"] == 3
    assert client.post("/admin/reload").status_code == 200


# ---------- chỉ chạy qua lệnh của skillops ----------
def test_create_app_uses_config_class(cfg, service):
    """create_app dựng app bằng lớp trong api.class, dùng SkillService singleton."""
    app = SkillAPIFactory().create_app(cfg)
    assert isinstance(app.state.skill_api, ClassifyAPI)
    assert app.state.service is service


@pytest.fixture
def bad_api_config(tmp_path):
    """Config có api.class không kế thừa SkillAPI."""
    (tmp_path / "khong_phai_api.py").write_text(
        "class NotAPI:\n    pass\n", encoding="utf-8"
    )
    (tmp_path / "data.jsonl").write_text(
        '{"text": "a", "label": "b"}\n', encoding="utf-8"
    )
    path = tmp_path / "skillops.yaml"
    path.write_text(
        textwrap.dedent("""\
            skill: {name: phan-loai-van-ban}
            eval: {dataset: data.jsonl}
            api: {class: "khong_phai_api:NotAPI"}
            """),
        encoding="utf-8",
    )
    return path


def test_load_class_rejects_non_skillapi(bad_api_config):
    """api.class không kế thừa SkillAPI -> TypeError."""
    cfg = ConfigLoader().load(bad_api_config, env_file=False)
    with pytest.raises(TypeError, match="kế thừa skillops.api.SkillAPI"):
        SkillAPIFactory().load_class(cfg)


def test_serve_rejects_non_skillapi(bad_api_config):
    """skillops serve với lớp sai -> exit 2."""
    with pytest.raises(SystemExit) as e:
        SkillOpsCLI.main(["--config", str(bad_api_config), "serve"])
    assert e.value.code == 2


def test_cli_bad_config_exits_2(tmp_path):
    """Config không tồn tại -> exit 2."""
    missing = str(tmp_path / "khong-co.yaml")
    with pytest.raises(SystemExit) as e:
        SkillOpsCLI.main(["--config", missing, "promote", "--version", "1"])
    assert e.value.code == 2


def cli_ops(registry, metrics):
    """SkillOps singleton dựng sẵn với cùng config mà CLI sẽ nạp."""
    cfg = ConfigLoader().load(CONFIG)
    gate = Gate.from_config(cfg.eval.gate, cfg.eval.compare_metric)
    return SkillOps(cfg, registry=registry, evaluator=FakeEvaluator(gate, metrics))


def test_cli_register_prints_version(skill_dir, capsys):
    """register in số version ra stdout (cho script / CI)."""
    cli_ops(FakeRegistry(), {})
    SkillOpsCLI.main(["--config", str(CONFIG), "register", "--skill", str(skill_dir)])
    assert capsys.readouterr().out.strip() == "1"


def test_cli_promote_rejected_exits_1():
    """promote không lên alias -> exit 1."""
    tags = {"accuracy": "0.5", "valid_json_rate": "1.0"}
    cli_ops(FakeRegistry([VersionFactory.make(1, tags)]), {})
    with pytest.raises(SystemExit) as e:
        SkillOpsCLI.main(["--config", str(CONFIG), "promote", "--version", "1"])
    assert e.value.code == 1
