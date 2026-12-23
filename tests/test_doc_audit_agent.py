"""Skill doc-audit (SAD / LLD / Sizing) chạy thành agent A2A
(examples/tham-dinh-sad-lld), offline.

Tài liệu bịa (kiem-thu/tao_bo_mau.py), LLM giả (kiem-thu/fake_doc_llm.py); mỗi lượt đi
đúng
đường prod: FakePlatform -> A2ACore -> TaskExecutor -> DocAuditAgent.review.
"""

import json
import time
from collections import Counter

import httpx
import pytest
import yaml
from conftest import ROOT
from fake_doc_llm import fake_llm

from skillops.a2a.card import AgentCard, check_declaration, load_declaration
from skillops.a2a.core import A2ACore
from skillops.a2a.io import PushNotifier
from skillops.a2a.llm import AUTH_ERRORS, FixedLlmFactory
from skillops.a2a.runtime import BuildInfo, RunEnv, TaskExecutor
from skillops.a2a.schema import ContractSchema
from skillops.a2a.testing import FakePlatform
from skillops.agent import AgentFactory, load_file_module
from skillops.config import AgentConfig

pytest.importorskip(
    "langgraph", reason="cần examples/tham-dinh-sad-lld/requirements.txt"
)
pytest.importorskip("pypdf")

EXAMPLE = ROOT / "examples/tham-dinh-sad-lld"
SKILL = EXAMPLE / "phat-trien-skill/skills/v1/doc-audit"
AGENT = ("doc-audit", "0.2.0")
TOTAL = 96
DETERMINISTIC = 19  # 7 section SAD + 5 section LLD + 7 sizing
OPTIONS = {"ma-du-an": "Mau", "ky": "2026-H2"}


class Harness:
    """Nền tảng giả + agent doc-audit."""

    def __init__(self, background=False, llm_factory=None):
        """background: chạy lượt ở luồng riêng (để huỷ giữa chừng, chạy song song);
        llm_factory: thay cách dựng model của lượt (mặc định: model truyền vào send)."""
        cls = "scripts/doc_audit_agent.py:DocAuditAgent"
        self.agent = AgentFactory().build(SKILL, AgentConfig(cls=cls), ROOT)
        self.card = AgentCard.compose(load_declaration(SKILL), *AGENT)
        self.platform = FakePlatform()
        self.llms = (
            {}
        )  # commandId -> model của lượt (như directLlm riêng của từng lệnh)
        env = RunEnv(
            self.card,
            BuildInfo("doc-audit", 1, "abc"),
            llm_factory=llm_factory
            or (lambda ctx: FixedLlmFactory(self.llms[ctx.cmd.command_id])(ctx)),
            auth_errors=AUTH_ERRORS,
        )
        executor = TaskExecutor(env, SKILL)
        start = {} if background else {"start": lambda fn: fn()}
        self.core = A2ACore(
            self.card, lambda t: executor.run(self.agent, t), PushNotifier, **start
        )

    def send(self, llm, inputs, edit=None, **options):
        """Gửi một lệnh; trả (task id, command id). edit(cmd): sửa lệnh trước khi gửi
        (như BE gửi tên / format tệp khác)."""
        cmd = self.platform.command(AGENT, inputs, options={**OPTIONS, **options})
        if edit is not None:
            edit(cmd)
        cid = cmd["correlation"]["commandId"]
        self.llms[cid] = llm
        url = self.platform.slot(f"{cid}/artifact-2")
        cmd["output"]["slots"].append(
            {"name": "artifact-2", "url": url, "maxBytes": 4 << 20}
        )
        task = self.core.send_message(self.platform.send_params(cmd))
        return task["id"], cid

    def run(self, llm, inputs, edit=None, **options):
        """Chạy trọn một lượt; trả (callback cuối, items theo mã, command id)."""
        tid, cid = self.send(llm, inputs, edit, **options)
        final = self.platform.wait_final(tid, 60)
        result = self.platform.read_json(f"{cid}/result")
        if result is not None:
            assert ContractSchema().errors("ResultDocument", result) == []
        items = {i["criterionCode"]: i for i in (result or {}).get("items", [])}
        return final, items, cid

    def error(self, cid):
        """error.json của lệnh (đã kiểm schema)."""
        doc = self.platform.read_json(f"{cid}/error.json")
        assert doc is not None and ContractSchema().errors("ErrorDocument", doc) == []
        return doc


@pytest.fixture(scope="module")
def docs(tmp_path_factory):
    """Bộ SAD + LLD + sizing mẫu."""
    from tao_bo_mau import make

    return {k: [v] for k, v in make(tmp_path_factory.mktemp("mau")).items()}


@pytest.fixture
def harness():
    """Harness chạy đồng bộ."""
    h = Harness()
    yield h
    h.platform.close()


def state(final):
    """TASK_STATE_X -> X."""
    return final["status"]["state"].removeprefix("TASK_STATE_")


# ---------- card ----------
def test_card_declaration_is_valid():
    """a2a/agent-card.yaml đúng schema AgentCard và đủ mọi trường như agent mẫu (trừ ô
    repo).
    """
    decl = load_declaration(SKILL)
    assert check_declaration(decl) == []
    sample = yaml.safe_load(
        (ROOT / "template_a2a/agent-urd-sample/agent-card.yaml").read_text()
    )
    missing = paths(sample) - paths(decl)
    # agent không nhận mã nguồn (ô repo), không có tuỳ chọn kiểu enum (options[].values)
    skipped = ("/inputs[]/repo", "/options[]/values")
    assert {m for m in missing if not any(s in m for s in skipped)} == set()
    params = decl["capabilities"]["extensions"][0]["params"]
    slots = [s["name"] for s in params["operations"][0]["outputSlots"]]
    assert slots == ["result", "artifact-1", "artifact-2"]
    assert [i["key"] for i in params["declaration"]["inputs"]] == [
        "sad",
        "lld",
        "sizing",
        "waivers",
    ]


def paths(node, at=""):
    """Mọi đường dẫn khoá trong một tài liệu YAML."""
    if isinstance(node, list):
        return {p for value in node for p in paths(value, f"{at}[]")}
    if not isinstance(node, dict):
        return set()
    found = {f"{at}/{key}" for key in node}
    return found.union(*(paths(v, f"{at}/{k}") for k, v in node.items()))


def test_predict_is_not_supported(harness):
    """Skill cần tệp: chỉ chạy qua A2A."""
    with pytest.raises(NotImplementedError):
        harness.agent.predict("x")


# ---------- một lượt ----------
def test_full_run(harness, docs):
    """Đủ ba tài liệu: 96 kết luận theo thứ tự checklist, báo cáo .md và AuditReport
    .json.
    """
    llm = fake_llm()
    final, items, cid = harness.run(llm, docs)
    assert state(final) == "COMPLETED"
    assert len(items) == TOTAL
    assert set(Counter(i["verdict"] for i in items.values())) <= {
        "pass",
        "fail",
        "needs_human",
        "na",
    }
    rule = [i for i in items.values() if i["source"] == "rule"]
    assert len(rule) == DETERMINISTIC and all(i["evidenceGrade"] == "A" for i in rule)
    assert items["SAD-DOC-01"]["verdict"] == "pass"
    for i in items.values():
        assert i["criteriaSetVersion"].startswith("c4-arch-checklist-96@")
        if i["verdict"] == "fail":
            assert i["fixSuggestion"] and i["evidence"]
    result = harness.platform.read_json(f"{cid}/result")
    assert result["usage"]["calls"] == llm.stats["calls"] > 0
    report = harness.platform.read(f"{cid}/artifact-1").decode()
    assert "SAD-DOC-01" in report
    full = json.loads(harness.platform.read(f"{cid}/artifact-2"))
    assert (
        full["verdict"] in ("PASS", "PASS_WITH_CONDITIONS", "FAIL")
        and len(full["results"]) == TOTAL
    )
    assert full["project_name"] == "Mau" and full["period"] == "2026-H2"


def test_progress_reaches_all_criteria(harness, docs):
    """Tiến độ done không giảm và tới đủ 96; usage cộng dồn không giảm."""
    llm = fake_llm()
    final, _, _ = harness.run(llm, docs)
    updates = harness.platform.updates(final["taskId"])
    progress = [u["metadata"].get("progress", {}) for u in updates]
    done = [p["done"] for p in progress if p.get("total") == TOTAL]
    assert done == sorted(done) and done[-1] == TOTAL
    calls = [
        u["metadata"]["usage"]["calls"] for u in updates if "usage" in u["metadata"]
    ]
    assert calls == sorted(calls) and calls[-1] == llm.stats["calls"]


def test_red_light_follows_critical_defects(harness, docs):
    """redLight chỉ ở lỗi còn hiệu lực mức critical (luật verdict FAIL của skill)."""
    _, items, cid = harness.run(fake_llm(), docs)
    full = json.loads(harness.platform.read(f"{cid}/artifact-2"))
    critical = {
        r["criterion_id"]
        for r in full["results"]
        if r["severity"] == "critical" and r["status"] in ("FAIL", "MISSING")
    }
    assert {c for c, i in items.items() if i["redLight"]} == critical
    assert (full["verdict"] == "FAIL") == bool(critical)


def test_only_sad_marks_other_criteria_not_reviewed(harness, docs):
    """Chỉ SAD: tiêu chí LLD, Sizing, đối chiếu là Chưa xét, kèm đúng đầu vào còn
    thiếu.
    """
    final, items, _ = harness.run(fake_llm(), {"sad": docs["sad"]})
    assert state(final) == "COMPLETED" and len(items) == TOTAL
    for code, item in items.items():
        if code.startswith("SAD-"):
            assert item["verdict"] != "not_reviewed"
        else:
            assert item["verdict"] == "not_reviewed", code
            keys = {m["inputKey"] for m in item["missingInputs"]}
            assert keys and keys <= {"lld", "sizing"}
    assert {m["inputKey"] for m in items["LLD-DOC-01"]["missingInputs"]} == {"lld"}


def test_without_llm_only_deterministic(harness, docs):
    """khong-llm: không gọi AI, 19 tiêu chí do code chấm, còn lại not_evaluated."""
    llm = fake_llm()
    final, items, _ = harness.run(llm, docs, **{"khong-llm": True})
    assert state(final) == "COMPLETED"
    assert llm.stats["calls"] == 0
    verdicts = Counter(i["verdict"] for i in items.values())
    assert verdicts["not_evaluated"] == TOTAL - DETERMINISTIC
    assert (
        sum(
            1
            for i in items.values()
            if i["source"] == "rule" and i["verdict"] != "not_evaluated"
        )
        == DETERMINISTIC
    )


def test_waivers_are_applied(harness, docs, tmp_path):
    """waivers.yaml của lệnh được áp sau khi chấm (follow_up trong AuditReport)."""
    waivers = tmp_path / "waivers.yaml"
    waivers.write_bytes((SKILL / "assets/waivers.example.yaml").read_bytes())
    final, _, cid = harness.run(
        fake_llm(), {**docs, "waivers": [waivers]}, **{"ma-du-an": "Demo"}
    )
    assert state(final) == "COMPLETED"
    full = json.loads(harness.platform.read(f"{cid}/artifact-2"))
    assert full["follow_up"] is not None
    assert {w["waiver_id"] for w in full["follow_up"]["waivers"]} >= {"W-2026H1-001"}


# ---------- lỗi ----------
def test_waivers_of_another_project_are_rejected(harness, docs, tmp_path):
    """waivers.yaml có project_id khác Mã dự án: INPUT-002, không áp ngoại lệ nhầm."""
    waivers = tmp_path / "waivers.yaml"
    waivers.write_bytes((SKILL / "assets/waivers.example.yaml").read_bytes())  # Demo
    final, _, cid = harness.run(fake_llm(), {**docs, "waivers": [waivers]})  # Mau
    assert state(final) == "FAILED"
    error = harness.error(cid)
    assert error["messageCode"] == "INPUT-002"
    assert error["userAction"]["inputKey"] == "waivers"


def test_without_llm_needs_no_ai_connection(docs):
    """khong-llm: lệnh không mang kết nối AI vẫn chạy; tắt khong-llm thì AGT-004."""
    from skillops.a2a.errors import need_ai_key

    def no_connection(ctx):
        raise need_ai_key("Lệnh không mang kết nối AI (directLlm.credential)")

    h = Harness(llm_factory=no_connection)
    try:
        final, items, _ = h.run(None, docs, **{"khong-llm": True})
        assert state(final) == "COMPLETED" and len(items) == TOTAL
        final, _, cid = h.run(None, docs)
        assert state(final) == "FAILED"
        assert h.error(cid)["messageCode"] == "AGT-004"
    finally:
        h.platform.close()


def test_without_sad_is_input_error(harness, docs):
    """Thiếu SAD (ô subject bắt buộc), kể cả khi có LLD + Sizing: INPUT-001 ở ô sad."""
    final, _, cid = harness.run(
        fake_llm(), {"lld": docs["lld"], "sizing": docs["sizing"]}
    )
    assert state(final) == "FAILED"
    error = harness.error(cid)
    assert (
        error["messageCode"] == "INPUT-001" and error["userAction"]["inputKey"] == "sad"
    )


def test_corrupt_file_is_input_error(harness, tmp_path):
    """Tệp .docx hỏng: INPUT-002, chỉ đúng ô hỏng."""
    bad = tmp_path / "sad.docx"
    bad.write_bytes(b"khong phai docx")
    final, _, cid = harness.run(fake_llm(), {"sad": [bad]})
    assert state(final) == "FAILED"
    error = harness.error(cid)
    assert (
        error["messageCode"] == "INPUT-002" and error["userAction"]["inputKey"] == "sad"
    )


def set_file(key, **fields):
    """edit cho Harness: đổi name / format của tệp đầu tiên ở ô `key` trong lệnh."""

    def edit(cmd):
        for item in cmd["inputs"]:
            if item["key"] == key:
                item["files"][0].update(fields)

    return edit


def test_file_name_without_extension_uses_declared_format(harness, docs):
    """BE gửi tên tệp không đuôi ("SAD") kèm format docx: vẫn đọc được."""
    edit = set_file("sad", name="SAD", format="docx")
    final, items, _ = harness.run(fake_llm(), docs, edit)
    assert state(final) == "COMPLETED" and len(items) == TOTAL
    assert items["SAD-DOC-01"]["verdict"] == "pass"


def test_file_without_name_or_format_is_sniffed(harness, docs, tmp_path):
    """Không đuôi, không format (hoặc format lạ): nhận ra .docx / .xlsx từ nội dung."""
    sad, sizing = tmp_path / "tai-lieu-1", tmp_path / "tai-lieu-2"
    sad.write_bytes(docs["sad"][0].read_bytes())
    sizing.write_bytes(docs["sizing"][0].read_bytes())
    final, items, _ = harness.run(fake_llm(), {"sad": [sad], "sizing": [sizing]})
    assert state(final) == "COMPLETED"
    assert items["SAD-DOC-01"]["verdict"] == "pass"
    assert items["SIZ-IN-01"]["verdict"] != "not_reviewed"


def test_wrong_format_is_input_error(harness, docs, tmp_path):
    """Sizing .txt: INPUT-002."""
    bad = tmp_path / "sizing.txt"
    bad.write_text("DAU 1000")
    final, _, cid = harness.run(fake_llm(), {"sad": docs["sad"], "sizing": [bad]})
    assert state(final) == "FAILED" and harness.error(cid)["messageCode"] == "INPUT-002"


def test_bad_waivers_is_input_error(harness, docs, tmp_path):
    """waivers.yaml sai: INPUT-002 ở ô waivers."""
    bad = tmp_path / "waivers.yaml"
    bad.write_text("waivers: [1, 2")
    final, _, cid = harness.run(fake_llm(), {**docs, "waivers": [bad]})
    assert (
        state(final) == "FAILED"
        and harness.error(cid)["userAction"]["inputKey"] == "waivers"
    )


@pytest.mark.parametrize(
    "options", [{"ma-du-an": ""}, {"ma-du-an": "a b"}, {"ky": "2026"}]
)
def test_bad_options_are_invalid_command(harness, docs, options):
    """Thiếu / sai mã dự án hoặc kỳ: TASK-400."""
    final, _, cid = harness.run(fake_llm(), docs, **options)
    assert state(final) == "FAILED" and harness.error(cid)["messageCode"] == "TASK-400"


def test_rejected_key_is_agt003(harness, docs):
    """Nhà cung cấp từ chối khoá: AGT-003, không trả 96 tiêu chí "cần người kiểm
    tra".
    """
    import anthropic

    response = httpx.Response(
        401, request=httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    )
    err = anthropic.AuthenticationError(
        "invalid x-api-key", response=response, body=None
    )
    final, _, cid = harness.run(fake_llm(fail_with=err), docs)
    assert state(final) == "FAILED"
    error = harness.error(cid)
    assert error["messageCode"] == "AGT-003" and error["usage"]["failedCalls"] > 0
    assert harness.platform.read(f"{cid}/result") is None


def test_all_llm_calls_failing_is_internal(harness, docs):
    """Mọi lời gọi AI đều lỗi (mạng, quá tải): AGT-001 retryable."""
    final, _, cid = harness.run(fake_llm(fail_with=RuntimeError("overloaded")), docs)
    assert state(final) == "FAILED"
    error = harness.error(cid)
    assert error["messageCode"] == "AGT-001" and error["retryable"] is True


# ---------- song song, huỷ ----------
def test_cancel_stops_the_run(docs):
    """Huỷ khi các reviewer đang gọi AI: CANCELED, không ghi result, không gọi tiếp."""
    h = Harness(background=True)
    try:
        llm = fake_llm(delay=0.5)
        tid, cid = h.send(llm, docs)
        deadline = time.monotonic() + 30
        while llm.stats["active"] < 2 and time.monotonic() < deadline:
            time.sleep(0.02)
        h.core.cancel_task({"id": tid})
        assert (
            h.platform.wait_final(tid, 30)["status"]["state"] == "TASK_STATE_CANCELED"
        )
        time.sleep(1.5)
        assert h.platform.read(f"{cid}/result") is None
        error = h.platform.read_json(f"{cid}/error.json")
        assert ContractSchema().errors("ErrorDocument", error) == []
        calls = llm.stats["calls"]
        assert calls < 7  # lượt đủ gọi 7 lần (6 lô + tóm tắt)
        assert error["usage"]["calls"] + error["usage"].get("failedCalls", 0) >= 1
    finally:
        h.platform.close()


def test_two_runs_in_parallel_keep_their_usage(docs):
    """Hai lượt cùng lúc (maxActiveTasks 2), mỗi lượt một model: usage không lẫn."""
    h = Harness(background=True)
    try:
        a, b = fake_llm(delay=0.05), fake_llm(delay=0.05)
        first = h.send(a, docs)
        second = h.send(b, {"sad": docs["sad"], "lld": docs["lld"]})
        for (tid, cid), llm in ((first, a), (second, b)):
            assert (
                h.platform.wait_final(tid, 60)["status"]["state"]
                == "TASK_STATE_COMPLETED"
            )
            result = h.platform.read_json(f"{cid}/result")
            assert result["usage"]["calls"] == llm.stats["calls"] > 0
    finally:
        h.platform.close()


# ---------- phần nhỏ ----------
@pytest.fixture(scope="module")
def module():
    """Module agent của skill."""
    return load_file_module(SKILL / "scripts/doc_audit_agent.py", "test_doc_audit")


def test_provider_and_vision_follow_the_model(module):
    """claude_cli: không đọc hình; ChatAnthropic: đọc hình bằng chính model của lượt."""
    from langchain_anthropic import ChatAnthropic

    from skillops.claude_cli import ClaudeCliChatModel

    run_llm = module.DocAuditAgent(SKILL, AgentConfig(), ROOT).pipeline.llm.RunLlm
    tracker = object.__new__(module.CallTracker)
    cli = module.run_llm(run_llm, ClaudeCliChatModel(model="sonnet"), "sonnet", tracker)
    assert (cli.provider, cli.vision, cli.cache) == ("claude_cli", None, False)
    api = module.run_llm(
        run_llm, ChatAnthropic(model="claude-sonnet-5-5", api_key="x"), "", tracker
    )
    assert api.provider == "anthropic" and api.vision is api.main and api.cache
    assert api.model == "claude-sonnet-5-5"
    assert tracker in api.main.callbacks


def test_original_cli_still_runs(tmp_path, docs):
    """Bản skill đã sửa vẫn chạy được bằng scripts/run_audit.py như bản gốc (không
    LLM).
    """
    import subprocess
    import sys

    cmd = [
        sys.executable,
        "-I",
        str(SKILL / "scripts/run_audit.py"),
        "--ma-du-an",
        "Mau",
    ]
    cmd += [a for k in ("sad", "lld", "sizing") for a in (f"--{k}", str(docs[k][0]))]
    cmd += ["--khong-llm", "--output-dir", str(tmp_path / "out")]
    proc = subprocess.run(
        cmd, cwd=tmp_path, capture_output=True, text=True, check=False
    )
    assert proc.returncode == 0, proc.stderr[-2000:]
    manifest = json.loads(proc.stdout.strip().splitlines()[-1])
    assert (
        manifest["status"] == "completed"
        and sum(manifest["counts"].values()) == DETERMINISTIC
    )
