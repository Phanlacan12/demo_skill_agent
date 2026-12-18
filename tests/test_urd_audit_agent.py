"""Skill urd-audit chạy thành agent A2A (examples/tham-dinh-urd), offline.

Tài liệu bịa (kiem-thu/tao_mau.py), LLM giả (kiem-thu/fake_anthropic.py); mỗi lượt đi
đúng đường prod: FakePlatform -> A2ACore -> TaskExecutor -> UrdAuditAgent.review.
"""

import io
import json
import threading
import time

import pytest
import yaml
from conftest import ROOT
from fake_anthropic import item, reply
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from skillops.a2a.card import AgentCard, check_declaration, load_declaration
from skillops.a2a.core import A2ACore
from skillops.a2a.io import PushNotifier
from skillops.a2a.llm import FixedLlmFactory
from skillops.a2a.runtime import BuildInfo, RunEnv, TaskExecutor
from skillops.a2a.schema import ContractSchema
from skillops.a2a.testing import FakePlatform
from skillops.agent import AgentFactory, load_file_module
from skillops.config import AgentConfig

docx = pytest.importorskip("docx", reason="cần examples/tham-dinh-urd/requirements.txt")
pytest.importorskip("openpyxl")
pytest.importorskip("spylls")

SKILL = ROOT / "examples/tham-dinh-urd/phat-trien-skill/skills/v1/urd-audit"
AGENT = ("urd-audit", "1.0.0")
NEEDS_SRS = {
    f"URD-{c}" for c in ("A03", "A04", "A06", "A08", "A16", "C04", "F03", "F06")
}
UPGRADE_ONLY = {"URD-E11", "URD-E13", "URD-E14"}


class FakeLlm(BaseChatModel):
    """Chat model giả: `respond(prompt)` trả câu trả lời; đo số lời gọi song song."""

    respond: object = staticmethod(reply)
    delay: float = 0
    stats: dict = {}

    @property
    def _llm_type(self):
        """Tên loại model."""
        return "fake"

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        """Một lời gọi."""
        with self.stats["lock"]:
            self.stats["prompts"].append(messages[-1].content)
            self.stats["active"] += 1
            self.stats["peak"] = max(self.stats["peak"], self.stats["active"])
        time.sleep(self.delay)
        with self.stats["lock"]:
            self.stats["active"] -= 1
        usage = {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15}
        msg = AIMessage(
            content=self.respond(messages[-1].content), usage_metadata=usage
        )
        return ChatResult(generations=[ChatGeneration(message=msg)])

    def _stream(self, messages, stop=None, run_manager=None, **kwargs):
        """Agent URD không dùng streaming."""
        raise NotImplementedError

    def bind_tools(self, tools, *, tool_choice=None, **kwargs):
        """Agent URD không dùng tool."""
        raise NotImplementedError


def fake_llm(respond=reply, delay=0.0):
    """FakeLlm mới, bộ đếm riêng."""
    stats = {"lock": threading.Lock(), "prompts": [], "active": 0, "peak": 0}
    return FakeLlm(respond=respond, delay=delay, stats=stats)


class Harness:
    """Nền tảng giả + agent URD."""

    def __init__(self, background=False):
        """background: chạy lượt ở luồng riêng (để huỷ giữa chừng)."""
        cls = "scripts/urd_audit_agent.py:UrdAuditAgent"
        self.agent = AgentFactory().build(SKILL, AgentConfig(cls=cls), ROOT)
        self.card = AgentCard.compose(load_declaration(SKILL), *AGENT)
        self.platform = FakePlatform()
        self.background = background

    def send(self, llm, inputs, **options):
        """Gửi một lệnh; trả (core, task id, command id)."""
        env = RunEnv(
            self.card,
            BuildInfo("urd-audit", 1, "abc"),
            llm_factory=FixedLlmFactory(llm),
        )
        executor = TaskExecutor(env, SKILL)
        start = {} if self.background else {"start": lambda fn: fn()}
        core = A2ACore(
            self.card, lambda t: executor.run(self.agent, t), PushNotifier, **start
        )
        cmd = self.platform.command(AGENT, inputs, options=options)
        slots = cmd["output"]["slots"]
        cid = cmd["correlation"]["commandId"]
        url = self.platform.slot(f"{cid}/artifact-2")
        slots.append({"name": "artifact-2", "url": url, "maxBytes": 4 << 20})
        task = core.send_message(self.platform.send_params(cmd))
        return core, task["id"], cid

    def run(self, llm, inputs, **options):
        """Chạy trọn một lượt; trả (callback cuối, items theo mã, command id)."""
        _, tid, cid = self.send(llm, inputs, **options)
        final = self.platform.wait_final(tid, 60)
        result = self.platform.read_json(f"{cid}/result")
        if result is not None:
            assert ContractSchema().errors("ResultDocument", result) == []
        items = {i["criterionCode"]: i for i in (result or {}).get("items", [])}
        return final, items, cid


@pytest.fixture(scope="module")
def docs(tmp_path_factory):
    """Cặp tài liệu mẫu."""
    from tao_mau import make

    urd, srs = make(tmp_path_factory.mktemp("mau"))
    return {"urd": [urd], "srs": [srs]}


@pytest.fixture
def harness():
    """Harness chạy đồng bộ."""
    h = Harness()
    yield h
    h.platform.close()


@pytest.fixture(scope="module")
def analyzed(docs, tmp_path_factory):
    """(Analyzer, urd_context) của tài liệu mẫu, có và không có SRS."""
    modules = {
        n: load_file_module(SKILL / "scripts" / f"{n}.py", "test_urd")
        for n in ("extract", "spellcheck", "analyze", "verify")
    }
    rules = json.loads((SKILL / "references/urd_checklist_rules.json").read_text())

    def build(*names):
        """Bước 0 + 1 cho các tài liệu."""
        out = tmp_path_factory.mktemp("run")
        for name in names:
            raw = modules["extract"].extract_docx(docs[name][0])
            (out / f"raw_{name}.json").write_text(json.dumps(raw))
        available = [n.upper() for n in names]
        manifest = {
            "product": "Mẫu",
            "product_type": "Mới",
            "docs_available": available,
        }
        (out / "manifest.json").write_text(json.dumps(manifest))
        modules["spellcheck"].run(out)
        analyzer = modules["analyze"].Analyzer(out, rules["rules"])
        context = analyzer.build()
        assert modules["verify"].gate1(str(out))
        return analyzer, {r["rule_id"]: r for r in context["rules"]}, context["trace"]

    return {"full": build("urd", "srs"), "no_srs": build("urd")}


# ---------- card ----------
def test_card_declaration_is_valid():
    """a2a/agent-card.yaml đúng schema AgentCard và đủ mọi trường như agent mẫu."""
    decl = load_declaration(SKILL)
    assert check_declaration(decl) == []
    sample = yaml.safe_load(
        (ROOT / "template_a2a/agent-urd-sample/agent-card.yaml").read_text()
    )
    missing = paths(sample) - paths(decl)
    assert {m for m in missing if "/inputs[]/repo" not in m} == set()


def paths(node, at=""):
    """Mọi đường dẫn khoá trong một tài liệu YAML."""
    if isinstance(node, list):
        return {p for value in node for p in paths(value, f"{at}[]")}
    if not isinstance(node, dict):
        return set()
    found = {f"{at}/{key}" for key in node}
    return found.union(*(paths(v, f"{at}/{k}") for k, v in node.items()))


@pytest.mark.parametrize("place", ["version", "params", "declaration"])
def test_card_check_reports_missing_identity(place):
    """Thiếu định danh ở chỗ nào thì check báo đúng chỗ đó; lệch nhau cũng báo."""
    decl = load_declaration(SKILL)
    params = decl["capabilities"]["extensions"][0]["params"]
    node = {"version": decl, "params": params, "declaration": params["declaration"]}
    key = "version" if place == "version" else "agentVersion"
    node[place][key] = "2.0.0"
    assert "agentVersion không khớp" in check_declaration(decl)[0]
    del node[place][key]
    assert len(check_declaration(decl)) == 1
    assert "thiếu" in check_declaration(decl)[0]


def test_predict_is_not_supported(harness):
    """Agent chỉ chạy qua A2A."""
    with pytest.raises(NotImplementedError, match="A2A"):
        harness.agent.predict("x")


# ---------- bước 0, 1 ----------
def test_trace_of_sample(analyzed):
    """Mã, mã nhảy, mục tiêu, bước, độ phủ SRS."""
    _, _, trace = analyzed["full"]
    assert [r["id"] for r in trace["urd_req_ids"]] == ["UR01", "UR02", "UR04"]
    assert trace["gaps_in_ids"] == ["UR02 → UR04 (khuyết 1 mã)"]
    assert trace["duplicate_ids"] == []
    assert [g["id"] for g in trace["goal_ids"]] == ["MT01", "MT02"]
    assert [s["id"] for s in trace["process_step_ids"]] == ["QLHS.01", "QLHS.02"]
    assert trace["srs_coverage"]["urd_not_in_srs"] == ["UR04"]


def test_merge_trace_drops_invented_ids(analyzed):
    """Ánh xạ của AI: mã G / S / R không có thật bị bỏ, phần còn lại ghép đúng."""
    analyzer, _, _ = analyzed["full"]
    answer = {"goals": {"G1": ["R2", "R99"], "G2": []}, "steps_without": ["S2", "S7"]}
    trace = analyzer.merge_trace(analyzer.trace(), answer)
    mapped = [(g["goal"], g["reqs"]) for g in trace["goal_to_reqs"]]
    assert mapped == [("MT01", ["UR02"])]
    assert trace["goals_without_reqs"] == ["MT02"]
    assert [s.split(" ")[0] for s in trace["steps_without_reqs"]] == ["QLHS.02"]
    assert [s["step"].split(" ")[0] for s in trace["step_to_reqs"]] == ["QLHS.01"]


def test_evidence_of_rules(analyzed):
    """Đúng chương, đúng phần đầu tài liệu, đúng bằng chứng SRS."""
    _, rules, _ = analyzed["full"]
    assert rules["URD-E05"]["heading_found"] == "YÊU CẦU CHỨC NĂNG"
    assert rules["URD-F03"]["heading_found"] == "CÁC YÊU CẦU PHI CHỨC NĂNG"
    assert "500 người dùng" in rules["URD-F03"]["cross_evidence"]["SRS"]
    assert "MAU_URD" in rules["URD-A03"]["section_text"]
    assert "Mục tiêu hệ thống" not in rules["URD-A03"]["section_text"]
    assert "MAU_SRS" in rules["URD-A03"]["cross_evidence"]["SRS"]
    assert "đủ 5 phần" in rules["URD-E05"]["section_text"]
    assert "từ chối" in rules["URD-D04"]["section_text"]
    assert rules["URD-G04"]["external_docs"] == ["STRATEGY"]


def test_missing_srs_is_recorded(analyzed):
    """Không nạp SRS: missing_docs đúng 8 rule, không có bằng chứng bịa."""
    _, rules, trace = analyzed["no_srs"]
    assert {k for k, r in rules.items() if r["missing_docs"]} == NEEDS_SRS
    assert not any(r["cross_evidence"] for r in rules.values())
    assert trace["srs_coverage"] is None


@pytest.mark.parametrize(
    "script",
    [SKILL / "scripts/extract.py", ROOT / "source_skill/urd_audit/extract.py"],
    ids=["agent", "ban-md"],
)
def test_word_auto_numbered_codes_are_read(tmp_path, script):
    """Cột mã đánh số tự động của Word (ô rỗng trong text) vẫn ra mã."""
    from docx.oxml import parse_xml
    from docx.oxml.ns import nsdecls

    doc = docx.Document()
    numbering = doc.part.numbering_part.element
    level = (
        '<w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="decimalZero"/>'
        '<w:lvlText w:val="UR%1"/></w:lvl>'
    )
    xml = f'<w:abstractNum {nsdecls("w")} w:abstractNumId="77">{level}</w:abstractNum>'
    numbering.insert(0, parse_xml(xml))
    ref = '<w:abstractNumId w:val="77"/>'
    numbering.append(parse_xml(f'<w:num {nsdecls("w")} w:numId="77">{ref}</w:num>'))
    table = doc.add_table(rows=3, cols=2)
    for row in table.rows[1:]:
        props = row.cells[0].paragraphs[0].paragraph_format.element.get_or_add_pPr()
        num = '<w:ilvl w:val="0"/><w:numId w:val="77"/>'
        props.append(parse_xml(f'<w:numPr {nsdecls("w")}>{num}</w:numPr>'))
    doc.save(tmp_path / "a.docx")
    extract = load_file_module(script, "test_urd")
    data = extract.extract_docx(tmp_path / "a.docx")["tables"][0]["data"]
    assert [r[0] for r in data] == ["", "UR01", "UR02"]


# ---------- trọn lượt ----------
def test_full_run(harness, docs):
    """59 kết luận đúng hợp đồng, hai artifact, dữ liệu cá nhân bị che."""
    final, items, cid = harness.run(fake_llm(), docs)
    assert final["status"]["state"] == "TASK_STATE_COMPLETED"
    assert final["metadata"]["slotsWritten"] == ["result", "artifact-1", "artifact-2"]
    assert len(items) == 59
    assert {k for k, i in items.items() if i["verdict"] == "na"} == UPGRADE_ONLY
    assert all(items[k]["source"] == "rule" for k in UPGRADE_ONLY)
    group_g = [i["verdict"] for k, i in items.items() if k.startswith("URD-G")]
    assert "pass" not in group_g and "na" not in group_g
    fails = [i for i in items.values() if i["verdict"] == "fail"]
    assert fails and all(i["fixSuggestion"] for i in fails)
    assert any(i["redLight"] for i in fails)
    raw = harness.platform.read(f"{cid}/result").decode()
    report = harness.platform.read(f"{cid}/artifact-1").decode()
    assert "hotro@example.com" not in raw + report and "[EMAIL]" in raw
    assert report.startswith("# Báo cáo Thẩm định URD")
    import openpyxl

    book = openpyxl.load_workbook(
        io.BytesIO(harness.platform.read(f"{cid}/artifact-2"))
    )
    assert book.sheetnames == ["URD"]  # checklist chỉ một sheet
    assert book["URD"].max_row > 59
    assert "Kết luận gợi ý:" in book["URD"]["A3"].value


def test_upgrade_product_is_scored(harness, docs):
    """Nâng cấp: E11, E13, E14 được chấm nhưng không bao giờ Đạt."""
    _, items, _ = harness.run(fake_llm(), docs, **{"loai-spdv": "nang-cap"})
    assert {items[k]["verdict"] for k in UPGRADE_ONLY} <= {"fail", "needs_human"}


def test_without_srs_never_passes_cross_rules(harness, docs):
    """Thiếu SRS: 8 rule đối chiếu không Đạt, nêu rõ cần SRS."""
    final, items, _ = harness.run(fake_llm(), {"urd": docs["urd"]})
    assert final["status"]["state"] == "TASK_STATE_COMPLETED"
    assert all(items[k]["verdict"] != "pass" for k in NEEDS_SRS)
    human = [items[k] for k in NEEDS_SRS if items[k]["verdict"] == "needs_human"]
    assert human and all("SRS" in i["needsHumanDetail"]["unclear"] for i in human)


def test_subagents_run_in_parallel(harness, docs):
    """Các lô chấm song song (tối đa 4); usage cộng dồn không giảm, done đủ 59."""
    llm = fake_llm(delay=0.1)
    final, items, _ = harness.run(llm, docs)
    assert len(items) == 59
    assert 2 <= llm.stats["peak"] <= 4
    updates = harness.platform.updates(final["taskId"])
    calls = [
        u["metadata"]["usage"]["calls"] for u in updates if "usage" in u["metadata"]
    ]
    assert calls == sorted(calls) and calls[-1] == len(llm.stats["prompts"])
    progress = [u["metadata"].get("progress", {}) for u in updates]
    done = [p["done"] for p in progress if p.get("total") == 59]
    assert done == sorted(done) and done[-1] == 59


def test_each_subagent_sees_only_its_rules(harness, docs):
    """Mỗi rule được giao cho đúng một subagent."""
    llm = fake_llm()
    harness.run(llm, docs)
    asked = [json.loads(reply(p)) for p in llm.stats["prompts"] if "Chấm đúng" in p]
    ids = [i["rule_id"] for batch in asked for i in batch]
    assert len(ids) == len(set(ids)) == 56  # trừ 3 rule chỉ áp dụng khi nâng cấp
    assert max(map(len, asked)) <= 9


def test_bad_answers_are_asked_again_then_left_to_human(harness, docs):
    """Trả rác mãi: hỏi 3 lần rồi giao người; task vẫn COMPLETED, không bịa kết luận."""

    def garbage(prompt):
        """Rule A01 luôn sai verdict; còn lại đúng."""
        answer = reply(prompt)
        return answer.replace(
            '"URD-A01", "verdict": "Đạt"', '"URD-A01", "verdict": "OK"'
        )

    llm = fake_llm(garbage)
    final, items, _ = harness.run(llm, docs)
    assert final["status"]["state"] == "TASK_STATE_COMPLETED"
    first = items["URD-A01"]
    assert (first["verdict"], first["source"]) == ("needs_human", "human_pending")
    retries = [p for p in llm.stats["prompts"] if "Chấm đúng 1 rule: URD-A01." in p]
    assert len(retries) == 2 and all("không hợp lệ" in p for p in retries)
    assert items["URD-A02"]["verdict"] == "pass"


def test_one_bad_reply_recovers(harness, docs):
    """Một lần trả lời hỏng: hỏi lại là đủ 59 kết luận của AI."""
    seen = []

    def flaky(prompt):
        """Lần gọi chấm đầu tiên trả văn xuôi."""
        if "Chấm đúng" in prompt and not seen:
            seen.append(1)
            return "Xin lỗi, tôi không thể."
        return reply(prompt)

    _, items, _ = harness.run(fake_llm(flaky), docs)
    assert not [i for i in items.values() if i["source"] == "human_pending"]


def test_document_without_headings_is_rejected(harness, tmp_path):
    """Không phải URD: FAILED INPUT-002 kèm việc cần làm, không gọi AI."""
    doc = docx.Document()
    doc.add_paragraph("Biên bản họp")
    doc.save(tmp_path / "x.docx")
    llm = fake_llm()
    final, items, cid = harness.run(llm, {"urd": [tmp_path / "x.docx"]})
    error = harness.platform.read_json(f"{cid}/error.json")
    assert final["status"]["state"] == "TASK_STATE_FAILED" and not items
    assert error["messageCode"] == "INPUT-002"
    assert error["userAction"]["inputKey"] == "urd"
    assert ContractSchema().errors("ErrorDocument", error) == []
    assert llm.stats["prompts"] == []


def test_corrupt_file_is_input_error(harness, tmp_path, docs):
    """SRS không phải .docx thật: lỗi đầu vào chỉ đúng ô srs."""
    (tmp_path / "srs.docx").write_bytes(b"khong phai zip")
    inputs = {"urd": docs["urd"], "srs": [tmp_path / "srs.docx"]}
    _, _, cid = harness.run(fake_llm(), inputs)
    error = harness.platform.read_json(f"{cid}/error.json")
    assert error["userAction"]["inputKey"] == "srs"


def test_cancel_stops_all_subagents(docs):
    """Huỷ khi subagent đang chạy: CANCELED, không ghi result, lô chờ không chạy."""
    h = Harness(background=True)
    try:
        llm = fake_llm(delay=0.4)
        core, tid, cid = h.send(llm, docs)
        deadline = time.monotonic() + 30
        while llm.stats["active"] < 4 and time.monotonic() < deadline:
            time.sleep(0.02)
        core.cancel_task({"id": tid})
        time.sleep(1.5)
        assert h.platform.wait_final(tid)["status"]["state"] == "TASK_STATE_CANCELED"
        assert h.platform.read(f"{cid}/result") is None
        error = h.platform.read_json(f"{cid}/error.json")
        assert ContractSchema().errors("ErrorDocument", error) == []
        assert error["usage"]["calls"] == len(llm.stats["prompts"])
        assert len(llm.stats["prompts"]) <= 5  # 1 truy vết + 4 subagent đang chạy
    finally:
        h.platform.close()


# ---------- phần nhỏ ----------
@pytest.fixture(scope="module")
def module():
    """Module agent của skill."""
    return load_file_module(SKILL / "scripts/urd_audit_agent.py", "test_urd")


def test_parse_json_tolerates_prose(module):
    """JSON trong khối code, sau chữ, sau ngoặc vuông của văn xuôi."""
    text = 'Theo [Mục 1]:\n```json\n[{"rule_id": "URD-A01"}]\n```'
    assert module.parse_json(text, list) == [{"rule_id": "URD-A01"}]
    assert module.parse_json('{"goals": {}}', dict) == {"goals": {}}
    assert module.parse_json("không có", list) is None


def test_evidence_grade_comes_from_the_document(module, analyzed):
    """Hạng căn cứ do đối chiếu tài liệu, không lấy độ tin cậy AI tự khai."""
    analyzer, _, trace = analyzed["full"]
    locator = module.Locator(analyzer, {"trace": trace})
    assert locator.grade("UR02 thiếu ngoại lệ") == "A"
    assert locator.grade("Mục Phạm vi") == "B"
    assert locator.grade("có ghi 'Cung cấp báo cáo cho lãnh đạo'") == "B"
    assert locator.grade("UR99, Bảng 999, 'câu không có trong tài liệu'") == "C"


def test_hard_rules_override_ai(module):
    """Đạt mà thiếu tài liệu, N/A ở nhóm G -> Cần người kiểm tra."""
    answer = item("URD-G04", 0) | {"source": "ai"}
    rule = {
        "missing_docs": [],
        "external_docs": ["STRATEGY"],
        "applies_to": "Mới, Nâng cấp",
    }
    enforce = module.UrdAuditAgent.enforce
    assert enforce(rule, answer)["verdict"] == "Cần người kiểm tra"
    assert enforce(rule, answer | {"verdict": "N/A"})["verdict"] == "Cần người kiểm tra"
    kept = enforce(rule, answer | {"verdict": "Không đạt"})
    assert (kept["verdict"], kept["source"]) == ("Không đạt", "ai")
