"""Phần lõi phục vụ agent A2A: SkillAgent (model / callbacks / log_content / close), UsageCollector, che dữ liệu,
đọc tệp, kết luận ItemResult, đóng gói card. Mọi đối tượng trả ra được kiểm theo a2a.schema.json của hợp đồng."""

# pylint: disable=protected-access

import io
import json
import logging
import uuid
import zipfile

import pytest
from fakes import FakeRegistry, make_version
from jsonschema import Draft202012Validator
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, LLMResult

from skillops import packaging
from skillops.a2a.domain import AgentError, Doc, ItemContext, not_reviewed_item, to_item
from skillops.a2a.reader import to_text
from skillops.agent import SkillAgent
from skillops.config import agent_version_for
from skillops.masking import Masker, secret_mark
from skillops.offline_model import OfflineSkillModel
from skillops.usage import UsageCollector
from skillops.utils import capture_logs

BUNDLE = json.loads(packaging.SCHEMA.read_text(encoding="utf-8"))


def check(defn: str, obj) -> None:
    Draft202012Validator({**BUNDLE, "$ref": f"#/$defs/{defn}"}).validate(obj)


# ---------- SkillAgent: các tham số dùng cho agent A2A ----------
def test_agent_accepts_model_instance_and_cleans_up(skill_dir):
    agent = SkillAgent(skill_dir, model=OfflineSkillModel(), max_steps=50)
    root = agent._root
    assert root.is_dir()
    with agent:
        assert agent.invoke("Đề nghị thanh toán kinh phí hội thảo")["don_vi"] == "Phòng Tài chính - Kế toán"
    assert not root.exists()
    assert agent.model_name == "OfflineSkillModel"


@pytest.fixture
def debug_root():
    """Root logger ở DEBUG trong test (mặc định của pytest là WARNING: log DEBUG sẽ không được ghi)."""
    root = logging.getLogger()
    old = root.level
    root.setLevel(logging.DEBUG)
    yield
    root.setLevel(old)


@pytest.mark.usefixtures("debug_root")
@pytest.mark.parametrize("log_content", [True, False])
def test_agent_log_content_flag(skill_dir, tmp_path, log_content):
    secret = "Trích yếu tuyệt đối không được ghi log XYZ-123"
    with capture_logs(tmp_path / "a.log") as path, SkillAgent(skill_dir, log_content=log_content) as agent:
        agent.invoke(secret)
    logged = path.read_text(encoding="utf-8")
    assert "agent.invoke" in logged  # đối chứng: log DEBUG thật sự được ghi
    assert ("XYZ-123" in logged) is log_content


def test_agent_callbacks_receive_model_calls(skill_dir):
    seen = []

    class Spy(UsageCollector):  # pylint: disable=too-many-ancestors
        def on_llm_end(self, response, *, run_id, **kwargs):
            seen.append(run_id)

    with SkillAgent(skill_dir, callbacks=[Spy(model="offline")]) as agent:
        agent.invoke("Báo cáo sự cố mạng")
    assert len(seen) == 3  # offline: đọc SKILL.md → chạy script → trả JSON


# ---------- UsageCollector ----------
def _llm_result(msg_id: str, usage: dict, model: str = "claude-sonnet-5-5-20261201") -> LLMResult:
    message = AIMessage(content="ok", response_metadata={"id": msg_id, "model": model, "usage": usage})
    return LLMResult(generations=[[ChatGeneration(message=message)]])


def test_usage_counts_raw_api_numbers():
    u = UsageCollector(model="claude-sonnet-5-5", prices={"claude-sonnet-5-5": {"input": 3, "output": 15}})
    for n in range(2):
        rid = uuid.uuid4()
        u.on_chat_model_start({}, [], run_id=rid)
        u.on_llm_end(
            _llm_result(
                f"msg_{n}",
                {
                    "input_tokens": 100,
                    "output_tokens": 20,
                    "cache_read_input_tokens": 50,
                    "cache_creation_input_tokens": 300,
                },
            ),
            run_id=rid,
        )
    snap = u.snapshot()
    check("Usage", snap)
    assert snap["inputTokens"] == 200  # KHÔNG gồm cache
    assert snap["cacheReadTokens"] == 100 and snap["cacheCreationTokens"] == 600
    assert snap["calls"] == 2 and snap["failedCalls"] == 0
    row = snap["byModel"][0]
    assert row["model"] == "claude-sonnet-5-5-20261201" and row["via"] == "direct"
    assert row["providerType"] == "anthropic_api" and row["requestIds"] == ["msg_0", "msg_1"]
    assert snap["costUsd"] == pytest.approx((200 * 3 + 40 * 15) / 1e6)


def test_usage_counts_failures_and_never_decreases():
    u = UsageCollector(model="claude-sonnet-5-5")
    before = u.snapshot()
    u.on_llm_error(RuntimeError("529"), run_id=uuid.uuid4())
    after = u.snapshot()
    check("Usage", after)
    assert after["failedCalls"] == 1 and after["calls"] == 0 and u.used
    assert after["byModel"][0]["requestIds"] == []  # via direct: requestIds bắt buộc, được phép rỗng
    assert all(after[k] >= before[k] for k in ("inputTokens", "outputTokens", "calls", "failedCalls"))


def test_usage_ignores_model_without_usage():
    u = UsageCollector(model="offline")
    u.on_llm_end(LLMResult(generations=[[ChatGeneration(message=AIMessage(content="x"))]]), run_id=uuid.uuid4())
    assert u.snapshot()["calls"] == 0 and not u.used


# ---------- che dữ liệu, dấu độ mật ----------
def test_masker_email_and_phone():
    m = Masker()
    out = m("Liên hệ nguyen.van.a@vnpt.vn hoặc 0912 345 678, +84912345678. Số 123/QĐ-UBND năm 2026")
    assert "[EMAIL]" in out and out.count("[PHONE]") == 2
    assert "@" not in out and "0912" not in out
    assert "123/QĐ-UBND" in out and "2026" in out
    assert m.total == 3


@pytest.mark.parametrize(
    "text, mark",
    [
        ("TUYỆT MẬT\nCông văn về ...", "TUYỆT MẬT"),
        ("UBND TỈNH X\n**MẬT**\nV/v ...", "MẬT"),
        ("Số: 12/CV\nĐộ mật: Tối mật\n...", "TỐI MẬT"),
        ("Hướng dẫn bảo vệ bí mật nhà nước năm 2026", None),
        ("Công văn về MẬT khẩu hệ thống", None),
    ],
)
def test_secret_mark(text, mark):
    assert secret_mark(text) == mark


# ---------- đọc tệp ----------
def _docx(paragraphs: list[str]) -> bytes:
    w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    body = "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragraphs)
    xml = f'<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="{w}"><w:body>{body}</w:body></w:document>'
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("word/document.xml", xml)
    return buf.getvalue()


def test_reader_docx_md_txt():
    assert to_text(_docx(["Báo cáo sự cố", "phần mềm"])) == "Báo cáo sự cố\nphần mềm"
    assert to_text("# Tờ trình\n\nĐề nghị tạm ứng".encode()) == "# Tờ trình\n\nĐề nghị tạm ứng"
    assert to_text("﻿có BOM".encode()) == "có BOM"
    # NFC: dấu tổ hợp → dựng sẵn
    assert to_text("sự cố".encode()) == "sự cố"


@pytest.mark.parametrize(
    "data, code",
    [
        (b"%PDF-1.7 ...", "unsupported_format"),
        (b"\x00\x01binary", "unsupported_format"),
        (b"PK\x03\x04not-a-zip", "parse_failed"),
        (b"   \n ", "parse_failed"),
    ],
)
def test_reader_rejects(data, code):
    with pytest.raises(AgentError) as e:
        to_text(data)
    assert e.value.code == code
    check("ErrorDocument", e.value.to_dict())


# ---------- ItemResult ----------
CTX = ItemContext(
    agent_version="1.3.0",
    criteria_set_version="3",
    prompt_version="3",
    prompt_hash="a" * 64,
    units=("Phòng Kỹ thuật - CNTT", "Văn phòng"),
    default_unit="Văn phòng",
)
DOC = Doc(ref="F1", label="Tệp 1", text="")


def test_item_pass_when_keywords_found():
    text = "Báo cáo   Sự cố phần mềm eOffice không gửi được văn bản"
    out = {"don_vi": "Phòng Kỹ thuật - CNTT", "ly_do": "sự cố, phần mềm", "valid_json": True}
    item = to_item(1, DOC, text, out, ctx=CTX, model="claude-sonnet-5-5")
    check("ItemResult", item)
    assert item["verdict"] == "pass" and item["evidenceGrade"] == "A" and item["confidence"] == 0.95
    assert [e["citationValid"] for e in item["evidence"]] == [True, True]
    assert all(e["quote"] in text for e in item["evidence"])  # trích dẫn nguyên văn
    assert item["criterionCode"] == "PLVB-01" and item["promptHash"] == "a" * 64


@pytest.mark.parametrize(
    "out",
    [
        {"don_vi": "Văn phòng", "ly_do": "không khớp, dùng mặc định", "valid_json": True},
        {"don_vi": "Phòng Bịa Đặt", "ly_do": "sự cố", "valid_json": True},
        {"don_vi": None, "ly_do": "lỗi", "valid_json": False},
        {"don_vi": "Phòng Kỹ thuật - CNTT", "ly_do": "máy chủ", "valid_json": True},  # từ khoá không có trong văn bản
    ],
)
def test_item_needs_human_when_not_verifiable(out):
    item = to_item(2, DOC, "Báo cáo sự cố", out, ctx=CTX, model="claude-sonnet-5-5")
    check("ItemResult", item)
    assert item["verdict"] == "needs_human" and item["confidence"] == 0.5 and 1 <= len(item["opinions"]) <= 2
    assert item["criterionCode"] == "PLVB-02"


def test_not_reviewed_item():
    item = not_reviewed_item(CTX)
    check("ItemResult", item)
    assert item["missingInputs"][0]["inputKey"] == "van-ban"


# ---------- đóng gói card ----------
def test_rendered_card_is_valid_and_direct_only():
    card = packaging.render_card(
        packaging.load_template(), agent_version="1.3.0", changelog="thử", eval_config="skills:/phan-loai-van-ban/3"
    )
    packaging.validate_card(card)
    params = card["capabilities"]["extensions"][0]["params"]
    assert card["version"] == params["agentVersion"] == params["declaration"]["agentVersion"] == "1.3.0"
    assert params["llmAccess"]["modes"] == ["direct"] and "wires" not in params
    assert params["declaration"]["masking"]["by"] == "agent"


def test_validate_card_reports_contract_errors():
    card = packaging.render_card(packaging.load_template(), agent_version="1.3.0", changelog="", eval_config="x")
    card["capabilities"]["extensions"][0]["params"]["declaration"]["integration"]["code"] = "plvb"
    with pytest.raises(packaging.CardError, match="integration"):
        packaging.validate_card(card)


def test_agent_version_convention():
    assert agent_version_for(3) == "1.3.0" and agent_version_for(12, patch=1) == "1.12.1"


def _pipeline(reg):
    from pipeline import SkillPipeline
    from skillops.config import Settings

    p = SkillPipeline.__new__(SkillPipeline)
    p.settings, p.registry, p.data = Settings(), reg, "data/eval.jsonl"
    return p


def test_package_writes_bundle_for_prod_version(skill_dir, tmp_path):
    tags = {"accuracy": "1.0", "valid_json_rate": "1.0", "stage": "prod", "eval_run_id": "r" * 32}
    reg = FakeRegistry([make_version(3, tags, status="active", digest="d" * 64)], alias_version=3, pull_dir=skill_dir)
    assert _pipeline(reg).package(3, build_dir=tmp_path / "build") == "1.3.0"
    lock = json.loads((tmp_path / "build" / "skill.lock.json").read_text(encoding="utf-8"))
    assert lock["registryVersion"] == 3 and lock["agentVersion"] == "1.3.0" and lock["digest"] == "d" * 64
    assert (tmp_path / "build" / "skill" / "phan-loai-van-ban" / "SKILL.md").is_file()
    assert reg.get(3).tags["agent_version"] == "1.3.0"
    assert reg.get(3).tags["agent_image"] == "agent-phan-loai-van-ban:1.3.0"


def test_package_refuses_version_not_in_prod(skill_dir, tmp_path):
    reg = FakeRegistry([make_version(4, {"stage": "candidate"})], pull_dir=skill_dir)
    assert _pipeline(reg).package(4, build_dir=tmp_path / "build") is None
    assert not (tmp_path / "build").exists()
    assert ("pull", 4) not in reg.calls


def test_all_packages_after_promote(skill_dir, monkeypatch):
    reg = FakeRegistry([make_version(1, {"accuracy": "0.95", "valid_json_rate": "1.0"})], pull_dir=skill_dir)
    p, packaged = _pipeline(reg), []
    monkeypatch.setattr(p, "register", lambda skill: 1)
    monkeypatch.setattr(p, "eval_version", lambda version: "run")
    monkeypatch.setattr(p, "package", lambda version: packaged.append(version) or "1.1.0")
    assert p.all("skills/v3/phan-loai-van-ban") is True
    assert reg.alias_version == 1 and packaged == [1]
    assert p.all("skills/v3/phan-loai-van-ban", package=False) is True and packaged == [1]
