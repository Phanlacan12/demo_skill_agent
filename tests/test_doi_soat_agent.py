"""Skill doi-soat-yeu-cau v4 chạy thành agent A2A (examples/doi-soat-yeu-cau), offline.

Đầu vào chỉ có SRS + kho mã (BE gửi cloneUrl + PAT, agent tự clone rồi chạy graphify).
Bộ mẫu bịa (kiem-thu/mau: SRS 6 yêu cầu, kho mã nhỏ), LLM giả
(kiem-thu/fake_doisoat_llm.py); mỗi lượt đi đúng đường prod: FakePlatform -> A2ACore
-> TaskExecutor -> DoiSoatAgent.review.
"""

import json
import shutil
import subprocess
from io import BytesIO
from types import SimpleNamespace

import pytest
from conftest import ROOT
from fake_doisoat_llm import STATUS, fake_llm

from skillops.a2a.card import AgentCard, check_declaration, load_declaration
from skillops.a2a.core import A2ACore
from skillops.a2a.errors import need_ai_key
from skillops.a2a.io import PushNotifier
from skillops.a2a.llm import AUTH_ERRORS, FixedLlmFactory
from skillops.a2a.runtime import BuildInfo, RunEnv, TaskExecutor
from skillops.a2a.schema import ContractSchema
from skillops.a2a.testing import CommandSpec, FakePlatform
from skillops.agent import AgentFactory, load_file_module
from skillops.config import AgentConfig, ConfigLoader

EXAMPLE = ROOT / "examples/doi-soat-yeu-cau"
DEV = EXAMPLE / "phat-trien-skill"
SKILL = DEV / "skills/v4/doi-soat-yeu-cau"
MAU = EXAMPLE / "kiem-thu/mau"
AGENT = ("doi-soat-yeu-cau", "1.0.3")
# test không phụ thuộc graphify trên máy: tự quét symbol
# (ca graphify thật ở dưới, skip nếu thiếu)
NO_GRAPHIFY = {"graphify": False}
REPO = {"ho-so": MAU / "code"}


class Harness:
    """Nền tảng giả + agent đối soát v3."""

    def __init__(self, llm_factory=None, options=None):
        """llm_factory: thay cách dựng model của lượt
        (mặc định: model truyền vào run)."""
        opts = NO_GRAPHIFY if options is None else options
        cfg = AgentConfig(cls="scripts/doi_soat_agent.py:DoiSoatAgent", options=opts)
        self.agent = AgentFactory().build(SKILL, cfg, ROOT)
        self.card = AgentCard.compose(load_declaration(SKILL), *AGENT)
        self.platform = FakePlatform()
        self.llms = {}
        env = RunEnv(
            self.card,
            BuildInfo("doi-soat-yeu-cau", 3, "abc"),
            llm_factory=llm_factory
            or (
                lambda ctx: FixedLlmFactory(self.llms[ctx.cmd.command_id], "fake")(ctx)
            ),
            auth_errors=AUTH_ERRORS,
        )
        executor = TaskExecutor(env, SKILL)
        self.core = A2ACore(
            self.card,
            lambda t: executor.run(self.agent, t),
            PushNotifier,
            start=lambda fn: fn(),
        )

    def run(self, llm, inputs, repos=None, clone=None, **options):
        """Một lượt; trả (trạng thái, items theo mã, command id). clone: `repositories`
        dạng cloneUrl + PAT như BE gửi (thay cho bản chụp `repos`)."""
        spec = CommandSpec(
            {k: [MAU / v] for k, v in inputs.items()},
            options=options,
            repositories=repos or {},
        )
        cmd = self.platform.build(spec, AGENT)
        if clone is not None:
            cmd["repositories"] = clone
        cid = cmd["correlation"]["commandId"]
        cmd["output"]["slots"].append(
            {
                "name": "artifact-2",
                "url": self.platform.slot(f"{cid}/artifact-2"),
                "maxBytes": 4 << 20,
            }
        )
        self.llms[cid] = llm
        task = self.core.send_message(self.platform.send_params(cmd))
        final = self.platform.wait_final(task["id"], 60)
        result = self.platform.read_json(f"{cid}/result")
        if result is not None:
            assert ContractSchema().errors("ResultDocument", result) == []
        items = {i["criterionCode"]: i for i in (result or {}).get("items", [])}
        state = final["status"]["state"].removeprefix("TASK_STATE_")
        return state, items, cid

    def error(self, cid):
        """error.json của lệnh (đã kiểm schema)."""
        doc = self.platform.read_json(f"{cid}/error.json")
        assert doc is not None and ContractSchema().errors("ErrorDocument", doc) == []
        return doc


@pytest.fixture
def harness():
    """Harness chạy đồng bộ."""
    h = Harness()
    yield h
    h.platform.close()


# ---------- card ----------
def test_card_declaration_is_valid():
    """a2a/agent-card.yaml đúng schema; đầu vào chỉ có srs (subject)
    và code (kho, PAT)."""
    decl = load_declaration(SKILL)
    assert check_declaration(decl) == []
    params = decl["capabilities"]["extensions"][0]["params"]
    inputs = {i["key"]: i for i in params["declaration"]["inputs"]}
    assert list(inputs) == ["srs", "code"]
    assert [k for k, i in inputs.items() if i.get("purpose") == "subject"] == ["srs"]
    assert {i["requirement"] for i in inputs.values()} == {"required"}
    assert inputs["code"]["kind"] == "repo"
    # BE gửi cloneUrl + PAT, agent tự clone; hợp đồng 1.9.0 không có `upload`
    assert inputs["code"]["repo"]["access"] == ["pat"]
    slots = [s["name"] for s in params["operations"][0]["outputSlots"]]
    assert slots == ["result", "artifact-1", "artifact-2"]


def test_dev_config_is_a2a():
    """skillops.yaml của v3 eval theo đường A2A; v1, v2 giữ config kiểu text."""
    cfg = ConfigLoader().load(DEV / "skillops.yaml", env_file=False)
    assert cfg.eval.mode == "a2a"
    text = ConfigLoader().load(DEV / "skillops-text.yaml", env_file=False)
    assert text.eval.mode != "a2a"


# ---------- một lượt ----------
def test_srs_json_with_repo(harness):
    """srs.json + kho mã: đủ 6 yêu cầu, verdict theo nhãn của skill,
    dẫn chứng file:dòng."""
    llm = fake_llm()
    state, items, cid = harness.run(llm, {"srs": "srs.json"}, REPO)
    assert state == "COMPLETED"
    verdicts = {c: i["verdict"] for c, i in items.items()}
    assert verdicts == {
        "S-001": "pass",
        "S-002": "fail",
        "S-003": "fail",
        "S-004": "fail",
        "S-005": "needs_human",
        "S-006": "fail",
    }
    assert items["S-002"]["redLight"] and items["S-006"]["redLight"]
    assert not items["S-003"][
        "redLight"
    ]  # Khớp một phần: không đạt, không phải lỗi nặng
    assert items["S-003"]["reason"].startswith("Khớp một phần.")
    code = [e for e in items["S-001"]["evidence"] if e.get("docRef") == "code"]
    assert (
        code
        and code[0]["location"].startswith("ho-so/src/")
        and code[0]["citationValid"]
    )
    # S-004: không có code ứng viên -> Thiếu không gọi AI; S-005 [NFR]: không gọi AI
    assert items["S-004"]["source"] == "rule" and items["S-005"]["source"] == "rule"
    assert (
        items["S-005"]["needsHumanDetail"]["suggestion"]
        == "Chuyển kiểm thử phi chức năng"
    )
    # chấm theo nhóm (batch_size 6): S-001, 002, 003, 006 cùng phân hệ -> 1 lời gọi
    # chấm + 1 lời gọi kiểm tra ngược (S-001 Khớp, S-003 Khớp một phần);
    # S-004 không ứng viên, S-005 [NFR]
    assert llm.stats["calls"] == 2
    xlsx = harness.platform.read(f"{cid}/artifact-1")
    from openpyxl import load_workbook

    assert "SRS-Code" in load_workbook(BytesIO(xlsx)).sheetnames
    summary = harness.platform.read(f"{cid}/artifact-2").decode()
    assert "SRS ↔ Code (6 yêu cầu)" in summary


def test_per_requirement_mode_still_works():
    """batch_size 1: chấm từng yêu cầu như match_code của skill
    (4 + 2 kiểm tra ngược)."""
    h = Harness(options={"graphify": False, "batch_size": 1})
    try:
        llm = fake_llm()
        state, items, _ = h.run(llm, {"srs": "srs.json"}, REPO)
        assert (
            state == "COMPLETED"
            and items["S-002"]["redLight"]
            and items["S-001"]["verdict"] == "pass"
        )
        assert llm.stats["calls"] == len(STATUS) + 2
    finally:
        h.platform.close()


def test_srs_md_is_extracted(harness):
    """SRS dạng .md: agent tự tách yêu cầu (AI) rồi đối soát với code."""
    state, items, _ = harness.run(fake_llm(), {"srs": "srs.md"}, REPO)
    assert state == "COMPLETED"
    assert set(items) == {f"S-00{n}" for n in range(1, 7)}
    assert items["S-005"]["verdict"] == "needs_human"  # [NFR] do bước tách gắn


def test_srs_md_cut_by_phan_he(harness):
    """Như chạy skill: có phan-he thì chỉ tách yêu cầu trong mục
    "Phân hệ <tên>" của SRS,
    gắn module; không thấy mục -> TASK-400 kèm danh sách phân hệ có trong SRS."""
    llm = fake_llm()
    state, items, _ = harness.run(
        llm, {"srs": "srs.md"}, REPO, **{"phan-he": "báo cáo"}
    )
    assert state == "COMPLETED"
    assert list(items) == [
        "S-001"
    ]  # mục 2.1 duy nhất của "Phân hệ Báo cáo", đánh mã lại
    state, _, cid = harness.run(
        fake_llm(), {"srs": "srs.md"}, REPO, **{"phan-he": "Nội trú"}
    )
    assert state == "FAILED"
    err = harness.error(cid)
    assert err["messageCode"] == "TASK-400" and "Hồ sơ một cửa" in err["detail"]


def test_limit_error_explains_by_phan_he():
    """Trần nội bộ của người vận hành (max_requirements): vượt -> TASK-400
    kèm số yêu cầu
    từng phân hệ (yêu cầu vẫn gắn phân hệ theo mục SRS) và việc người chạy cần làm."""
    harness = Harness(options={"graphify": False, "max_requirements": 2})
    state, _, cid = harness.run(fake_llm(), {"srs": "srs.md"}, REPO)
    assert state == "FAILED"
    err = harness.error(cid)
    assert err["messageCode"] == "TASK-400"
    assert "Theo phân hệ" in err["detail"] and "Hồ Sơ Một Cửa: 5" in err["detail"]
    action = err["userAction"]
    assert action["actor"] == "runner" and "Phân hệ cần đối soát" in action["detail"]
    assert {i["location"] for i in action["items"]} == {
        "1. Phân Hệ Hồ Sơ Một Cửa",
        "2. Phân Hệ Báo Cáo",
    }
    harness.platform.close()


def test_no_request_limit_in_card():
    """Card 1.0.3 không còn tuỳ chọn giới hạn số yêu cầu."""
    decl = load_declaration(SKILL)
    opts = decl["capabilities"]["extensions"][0]["params"]["declaration"]["options"]
    assert [o["key"] for o in opts] == ["phan-he", "ma-yeu-cau"]
    assert decl["version"] == "1.0.3"


def test_needs_repo(harness):
    """Lệnh không có kho mã -> INPUT-001, chỉ ô code."""
    state, _, cid = harness.run(fake_llm(), {"srs": "srs.json"})
    assert state == "FAILED"
    err = harness.error(cid)
    assert err["messageCode"] == "INPUT-001"
    assert err["userAction"]["inputKey"] == "code"


@pytest.fixture
def remote(tmp_path, monkeypatch):
    """Kho git "trên máy chủ SCM": cloneUrl https:// (đúng schema) được git đổi sang kho
    cục bộ bằng url.insteadOf trong GIT_CONFIG_GLOBAL; trả (cloneUrl, commit)."""
    src = tmp_path / "remote"
    shutil.copytree(MAU / "code", src)
    git = ["git", "-C", str(src), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run(["git", "init", "-q", str(src)], check=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "v1"], check=True)
    sha = subprocess.run(
        [*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    ).stdout.strip()
    (src / "src/ho_so.js").write_text(
        "// commit sau: không được lấy\n", encoding="utf-8"
    )
    subprocess.run([*git, "commit", "-qam", "v2"], check=True)
    subprocess.run(
        ["git", "-C", str(src), "config", "uploadpack.allowAnySHA1InWant", "true"],
        check=True,
    )
    url = "https://git.vi-du.local/du-an/ho-so.git"
    cfg = tmp_path / "gitconfig"
    cfg.write_text(f'[url "file://{src}"]\n\tinsteadOf = {url}\n', encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(cfg))
    return url, sha


def test_clone_by_url_and_pat(harness, remote):
    """BE gửi cloneUrl + PAT (không có bản chụp): agent tự clone ĐÚNG commitV2 rồi đối
    soát; PAT không lọt vào kết quả."""
    url, sha = remote
    repo = {
        "subsystemCode": "ho-so",
        "scmConnectionId": "Scm1",
        "repositoryPath": "du-an/ho-so",
        "commitV2": sha,
        "cloneUrl": url,
        "scm": {"provider": "gitlab"},
        "credential": {
            "kind": "pat",
            "secret": "glpat-bi-mat-123",
            "expiresAt": "2099-01-01T00:00:00Z",
        },
    }
    state, items, cid = harness.run(fake_llm(), {"srs": "srs.json"}, clone=[repo])
    assert state == "COMPLETED"
    assert (
        items["S-001"]["verdict"] == "pass"
    )  # luuHoSo có ở commit đã ghim, không ở commit sau
    code = [e for e in items["S-001"]["evidence"] if e.get("docRef") == "code"]
    assert code and code[0]["location"].startswith("ho-so/src/ho_so.js")
    raw = json.dumps(harness.platform.read_json(f"{cid}/result"))
    assert "glpat-bi-mat-123" not in raw


@pytest.mark.skipif(shutil.which("graphify") is None, reason="máy không có graphify")
def test_real_graphify():
    """Mặc định agent tự chạy graphify (--no-cluster) trên kho của lượt."""
    h = Harness(options={})
    try:
        state, items, _ = h.run(fake_llm(), {"srs": "srs.json"}, REPO)
        assert state == "COMPLETED" and len(items) == 6
        code = [e for e in items["S-001"]["evidence"] if e.get("docRef") == "code"]
        assert code and code[0]["location"].startswith("ho-so/src/")
    finally:
        h.platform.close()


def test_graphify_missing_is_agent_error():
    """Không có lệnh graphify: lượt lỗi rõ ràng (lỗi của agent, không phải của lệnh)."""
    h = Harness(options={"graphify_cli": "khong-co-graphify"})
    try:
        state, _, cid = h.run(fake_llm(), {"srs": "srs.json"}, REPO)
        assert state == "FAILED"
        assert h.error(cid)["errorCode"] == "internal"
    finally:
        h.platform.close()


def test_module_filter_and_limit(harness):
    """phan-he chọn đúng phân hệ; lệnh không còn giới hạn số yêu cầu;
    ma-yeu-cau lạ -> TASK-400."""
    state, items, _ = harness.run(
        fake_llm(), {"srs": "srs.json"}, REPO, **{"phan-he": "báo cáo"}
    )
    assert state == "COMPLETED" and list(items) == ["S-004"]
    state, items, _ = harness.run(
        fake_llm(), {"srs": "srs.json"}, REPO
    )  # không giới hạn từ lệnh
    assert state == "COMPLETED" and len(items) == 6
    state, _, cid = harness.run(
        fake_llm(), {"srs": "srs.json"}, REPO, **{"ma-yeu-cau": "S-999"}
    )
    assert state == "FAILED" and harness.error(cid)["messageCode"] == "TASK-400"


def test_ai_error_of_one_requirement_is_isolated(harness):
    """AI lỗi ở mọi lời gọi (không phải lỗi khoá): yêu cầu cần AI thành Chưa chấm; không
    lời gọi nào thành công -> lượt lỗi, nền tảng thử lại (retryable)."""
    state, _, cid = harness.run(
        fake_llm(fail_with=RuntimeError("quá tải")), {"srs": "srs.json"}, REPO
    )
    assert state == "FAILED"
    err = harness.error(cid)
    assert err["retryable"] is True


def test_missing_ai_connection():
    """Lệnh không có kết nối AI dùng được -> AGT-004
    (lỗi của lệnh, không phải agent)."""

    def no_llm(ctx):
        raise need_ai_key("Lệnh không có directLlm")

    h = Harness(llm_factory=no_llm)
    try:
        state, _, cid = h.run(None, {"srs": "srs.json"}, REPO)
        assert state == "FAILED"
        assert h.error(cid)["messageCode"] == "AGT-004"
    finally:
        h.platform.close()


def test_bad_format_is_input_error(harness, tmp_path):
    """Tệp SRS sai định dạng -> INPUT-002 kèm ô cần thay."""
    bad = tmp_path / "srs.xlsx"
    bad.write_bytes(b"PK\x03\x04 khong phai docx")
    spec_inputs = {"srs": str(bad)}
    state, _, cid = harness.run(fake_llm(), spec_inputs, REPO)
    assert state == "FAILED"
    err = harness.error(cid)
    assert err["messageCode"] == "INPUT-002" and err["userAction"]["inputKey"] == "srs"


# ---------- chỉ mục code ----------
def tools():
    """scripts/chi_muc_code.py của v3."""
    return load_file_module(SKILL / "scripts/chi_muc_code.py")


def test_builtin_index_finds_symbols():
    """Tự quét: hàm JS thành node callable, có cạnh contains / calls."""
    graph = tools().build_graph(MAU, [MAU / "code"])
    labels = {n["label"] for n in graph["nodes"] if n["_callable"]}
    assert {
        "luuHoSo()",
        "traCuuHoSo()",
        "xoaHoSo()",
        "duyetHoSo()",
        "tuChoiHoSo()",
    } <= labels
    assert {n["source_file"] for n in graph["nodes"]} >= {
        "code/src/ho_so.js",
        "code/web/ho_so.html",
    }
    rel = {e["relation"] for e in graph["links"]}
    assert {"contains", "calls"} <= rel


def test_graph_of_command_is_normalized():
    """graph.json dựng ở thư mục khác (đường dẫn thừa đầu) vẫn khớp tệp trong kho."""
    raw = {
        "nodes": [
            {
                "id": "a",
                "label": "luuHoSo",
                "file_type": "code",
                "source_file": "x/y/src/ho_so.js",
            },
            {
                "id": "b",
                "label": "khong",
                "file_type": "code",
                "source_file": "src/khong_co.js",
            },
        ],
        "links": [],
    }
    graph, files = tools().normalize_graph(raw, MAU, [MAU / "code"])
    assert files == 1
    assert [n["source_file"] for n in graph["nodes"]] == ["code/src/ho_so.js"]


# ---------- scorer ----------
def test_a2a_scorers():
    """Scorer A2A đọc nhãn từ reason, cùng tên metric với bản text."""
    import doisoat_scorers as sc

    items = [
        {"criterionCode": "S-1", "reason": "Khớp một phần. x"},
        {"criterionCode": "S-2", "reason": "Khớp. x"},
        {"criterionCode": "S-3", "reason": "Mâu thuẫn. x"},
        {"criterionCode": "S-4", "reason": "Chưa xét: thiếu kho"},
    ]
    result = SimpleNamespace(output={"result": {"items": items}})
    case = SimpleNamespace(
        expected={
            "S-1": "Khớp một phần",
            "S-2": "Sai lệch",
            "S-3": "Sai lệch",
            "S-4": "Khớp",
        }
    )
    assert sc.a2a_labels(result) == {
        "S-1": "Khớp một phần",
        "S-2": "Khớp",
        "S-3": "Sai lệch",
    }
    assert sc.DungNhanA2A().score(result, case).value == pytest.approx(0.5)
    assert sc.BoLotSaiLechA2A().score(result, case).value == pytest.approx(0.5)
    assert sc.DungNhanA2A.name == sc.DungNhan.name == "accuracy"
    cost = sc.ChiPhiPhatA2A().score(result, case).value
    assert cost == pytest.approx((0 + 10 + 0 + 0) / 4)


# ---------- chạy được với MỌI model (BE chọn model nào cũng được) ----------
def verdicts(items):
    """Kết luận từng yêu cầu (để so hai lượt)."""
    return {code: (i["verdict"], i.get("redLight", False)) for code, i in items.items()}


@pytest.mark.parametrize(
    "variant",
    [
        pytest.param({"sloppy": True}, id="model-au"),
        pytest.param({"structured": False}, id="khong-structured-output"),
        pytest.param({"sloppy": True, "structured": False}, id="ca-hai"),
    ],
)
def test_any_model_same_verdicts(harness, variant):
    """Model trả lệch schema (thiếu section / quote / note, keywords là chuỗi, mã "s1",
    trạng thái viết thường, số dòng là chuỗi, enum "CRITICAL", một nhóm lỗi IndexError)
    hoặc không hỗ trợ structured output: lượt vẫn COMPLETED, cùng kết luận với
    model chuẩn, có đủ ma trận Excel + tóm tắt (lượt ILIS từng sập KeyError
    'section' ở bước ghi Excel).
    """
    state, good, _ = harness.run(fake_llm(), {"srs": "srs.md"}, REPO)
    assert state == "COMPLETED"
    state, got, cid = harness.run(fake_llm(**variant), {"srs": "srs.md"}, REPO)
    assert state == "COMPLETED", harness.platform.read_json(f"{cid}/error.json")
    assert verdicts(got) == verdicts(good)
    xlsx = harness.platform.read(f"{cid}/artifact-1")
    assert xlsx and harness.platform.read(f"{cid}/artifact-2")
    from openpyxl import load_workbook

    assert load_workbook(BytesIO(xlsx)).sheetnames


def test_conform_fills_and_coerces():
    """chuan_hoa_ai.conform: đủ trường bắt buộc, đúng kiểu,
    enum lệch -> hợp lệ hoặc rỗng."""
    ai = load_file_module(SKILL / "scripts/chuan_hoa_ai.py", "chuan_hoa_ai_test")
    agent = Harness().agent
    schema = {
        "type": "object",
        "properties": {
            "results": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "srs_id": {"type": "string"},
                        **agent.ds.CODE_SCHEMA["properties"],
                    },
                    "required": ["srs_id", *agent.ds.CODE_SCHEMA["required"]],
                },
            }
        },
        "required": ["results"],
    }
    got = ai.conform(
        {
            "results": [
                {
                    "srs_id": 7,
                    "status": "khớp MỘT phần",
                    "evidence": {"file": "a.js", "line_start": "12", "line_end": 15.0},
                    "contradictions": [{"severity": "CRITICAL"}, "rác"],
                },
                "rác",
                {"status": "Đạt"},
            ]
        },
        schema,
    )
    first, second = got["results"]
    assert first["srs_id"] == "7" and first["status"] == "Khớp một phần"
    assert first["evidence"] == [{"file": "a.js", "line_start": 12, "line_end": 15}]
    assert first["contradictions"] == [
        {"severity": "critical", "srs_detail": "", "code_behavior": ""}
    ]
    assert first["note"] == ""
    assert (
        second["status"] == "" and second["evidence"] == [] and second["srs_id"] == ""
    )
    assert ai.conform(None, schema) == {"results": []}
    assert ai.srs_key("s1") == ai.srs_key(" S 001 ") == "S-001"
    assert ai.json_from_text('ok:\n```json\n{"a": 1}\n```') == {"a": 1}
    assert ai.json_from_text('trả lời {"a": {"b": 2}} xong') == {"a": {"b": 2}}


def test_extract_splits_part_model_cannot_answer(harness):
    """Model không trả lời nổi một phần SRS (vd giới hạn đầu ra nhỏ,
    câu trả lời bị cắt):
    agent chia đôi phần đó rồi tách lại, vẫn đủ yêu cầu và cùng kết luận."""
    state, good, _ = harness.run(fake_llm(), {"srs": "srs.md"}, REPO)
    state, got, cid = harness.run(fake_llm(max_doc=600), {"srs": "srs.md"}, REPO)
    assert state == "COMPLETED", harness.platform.read_json(f"{cid}/error.json")
    assert verdicts(got) == verdicts(good)
