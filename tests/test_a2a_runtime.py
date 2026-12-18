"""Chạy một lượt A2A (skillops/a2a/runtime.py): review(ctx) -> khe result / error.json.

Đi đúng đường prod: A2ACore nhận SendMessage, TaskExecutor chạy agent, tải tệp qua URL
ký sẵn và gửi callback thật tới FakePlatform; mọi tài liệu được kiểm theo schema.
"""

import io
import tarfile
from pathlib import Path

import pytest
import yaml

from skillops.a2a.card import AgentCard
from skillops.a2a.core import A2ACore, State
from skillops.a2a.errors import input_invalid, replace_input
from skillops.a2a.io import PushNotifier
from skillops.a2a.runtime import (
    Artifact,
    BuildInfo,
    ReviewResult,
    RunEnv,
    TaskExecutor,
    task_prompt,
)
from skillops.a2a.schema import ContractSchema
from skillops.a2a.testing import FakePlatform
from skillops.a2a.usage import Call
from skillops.agent import BaseAgent

DECLARATION = Path(__file__).parent / "data" / "a2a" / "agent-card.yaml"
AGENT = ("urd-test", "1.0.0")


def evidence(quote="Mục 1"):
    """Một dẫn chứng hợp lệ."""
    return [{"location": "dòng 1", "quote": quote, "citationValid": True}]


PASS = {"criterionCode": "BM-01", "verdict": "pass", "reason": "Đủ mục"}
FAIL = {"criterionCode": "BM-02", "verdict": "fail", "reason": "Thiếu"}


class Harness:
    """FakePlatform + A2ACore chạy đồng bộ + TaskExecutor cho một agent."""

    def __init__(self, agent, tmp_path, llm_factory=None):
        """agent: đối tượng có review(ctx)."""
        decl = yaml.safe_load(DECLARATION.read_text(encoding="utf-8"))
        self.card = AgentCard.compose(decl, *AGENT)
        self.platform = FakePlatform()
        env = RunEnv(
            self.card, BuildInfo("urd-test", 7, "abc"), llm_factory=llm_factory
        )
        skill_dir = tmp_path / "skill"
        skill_dir.mkdir(exist_ok=True)
        self.executor = TaskExecutor(env, skill_dir)
        self.core = A2ACore(
            self.card,
            lambda task: self.executor.run(agent, task),
            PushNotifier,
            start=lambda fn: fn(),
        )
        self.urd = tmp_path / "urd.md"
        self.urd.write_text("# URD\n## 1. Phạm vi\nnội dung\n", encoding="utf-8")

    def run(self, **extra):
        """Gửi một lệnh, trả (task_id, commandId, callback cuối)."""
        cmd = self.platform.command(AGENT, {"urd": [self.urd]}, **extra)
        task = self.core.send_message(self.platform.send_params(cmd))
        final = self.platform.wait_final(task["id"], timeout=10)
        return task["id"], cmd["correlation"]["commandId"], final

    def close(self):
        """Tắt nền tảng giả."""
        self.platform.close()


@pytest.fixture
def harness(tmp_path):
    """Dựng Harness cho một agent; tự tắt sau test."""
    made = []

    def make(agent, **kw):
        """Harness mới cho agent."""
        h = Harness(agent, tmp_path, **kw)
        made.append(h)
        return h

    yield make
    for h in made:
        h.close()


class GoodAgent:
    """Đọc URD, báo tiến độ, trả 2 kết luận + báo cáo; có trường lạ."""

    def __init__(self):
        """Chưa chạy lượt nào."""
        self.seen = {}

    def review(self, ctx):
        """Chấm theo nội dung tệp."""
        text = ctx.file("urd", required=True).read_text(encoding="utf-8")
        self.seen = {"text": text, "options": ctx.options, "repos": ctx.repos}
        ctx.progress("scoring_progress", "Chấm mục", 1, 2)
        return ReviewResult(
            items=[
                {**PASS, "evidence": evidence(), "evidenceGrade": "A", "la": 1},
                {**FAIL, "evidence": evidence(), "fixSuggestion": "Thêm mục 2"},
            ],
            artifacts={"artifact-1": Artifact.text("# Báo cáo")},
        )


def test_completed_run_writes_valid_result(harness):
    """COMPLETED: result hợp lệ, trường bắt buộc được điền, artifact được ghi."""
    agent = GoodAgent()
    h = harness(agent)
    task_id, cid, final = h.run()
    assert final["status"]["state"] == State.COMPLETED
    assert final["metadata"]["slotsWritten"] == ["result", "artifact-1"]
    doc = h.platform.read_json(f"{cid}/result")
    ContractSchema().check("ResultDocument", doc)
    first, second = doc["items"]
    assert "la" not in first
    assert first["confidence"] == 0.95 and second["confidence"] == 0.5
    assert first["agentVersion"] == "1.0.0"
    assert first["promptVersion"] == "urd-test@7"
    assert len(first["promptHash"]) == 64
    assert h.platform.read(f"{cid}/artifact-1") == "# Báo cáo".encode()
    assert agent.seen["text"].startswith("# URD")
    assert agent.seen["options"] == {"che-do-ai": "toan-van"}  # mặc định của card
    assert agent.seen["repos"] == []
    for update in h.platform.updates(task_id):
        ContractSchema().check("StatusUpdateEvent", {"statusUpdate": update})


def test_agent_error_writes_error_json(harness):
    """AgentError: error.json đúng schema (kèm userAction), FAILED."""

    class Missing:
        """Báo thiếu tệp."""

        def review(self, ctx):
            """Lỗi đầu vào."""
            raise input_invalid(
                "INPUT-001",
                "Thiếu URD",
                user_action=replace_input("urd", "Tải URD", "Tải tệp .md"),
            )

    h = harness(Missing())
    _, cid, final = h.run()
    assert final["status"]["state"] == State.FAILED
    assert final["metadata"]["errorCode"] == "input_invalid"
    err = h.platform.read_json(f"{cid}/error.json")
    ContractSchema().check("ErrorDocument", err)
    assert err["userAction"]["inputKey"] == "urd"
    assert h.platform.read(f"{cid}/result") is None


def test_unexpected_error_is_internal_and_hidden(harness):
    """Lỗi lạ: error.json internal không lộ chi tiết; nền tảng nhận FAILED."""

    class Crash:
        """Ném lỗi lạ."""

        def review(self, ctx):
            """Lỗi ngoài dự kiến."""
            raise KeyError("bi-mat-noi-bo")

    h = harness(Crash())
    cmd = h.platform.command(AGENT, {"urd": [h.urd]})
    with pytest.raises(KeyError):
        h.core.send_message(h.platform.send_params(cmd))
    cid = cmd["correlation"]["commandId"]
    err = h.platform.read_json(f"{cid}/error.json")
    assert err["messageCode"] == "AGT-001"
    assert "bi-mat" not in err["detail"]
    assert h.platform.callbacks[-1]["statusUpdate"]["status"]["state"] == State.FAILED


def test_invalid_items_are_rejected_before_writing(harness):
    """Kết luận sai hợp đồng (pass không có evidence): không ghi result, AGT-001."""

    class Sloppy:
        """Thiếu dẫn chứng."""

        def review(self, _ctx):
            """pass không evidence."""
            return ReviewResult(items=[dict(PASS)])

    h = harness(Sloppy())
    _, cid, final = h.run()
    assert final["status"]["state"] == State.FAILED
    assert h.platform.read(f"{cid}/result") is None
    assert h.platform.read_json(f"{cid}/error.json")["messageCode"] == "AGT-001"


def test_cancel_stops_without_output(harness):
    """Huỷ giữa lượt: CANCELED, không ghi result hay error.json."""

    class Cancelled:
        """Nền tảng huỷ trong lúc chạy."""

        def review(self, ctx):
            """Huỷ rồi kiểm."""
            ctx.task.cancel()
            ctx.check()
            return ReviewResult(items=[dict(PASS)])

    h = harness(Cancelled())
    _, cid, final = h.run()
    assert final["status"]["state"] == State.CANCELED
    assert h.platform.read(f"{cid}/result") is None
    assert h.platform.read(f"{cid}/error.json") is None


def test_cancel_after_llm_call_reports_usage(harness):
    """Huỷ sau khi đã gọi AI: error.json mang usage, vẫn không có result."""

    class Cancelled:
        """Gọi AI một lần rồi bị huỷ."""

        def review(self, ctx):
            """Ghi usage, huỷ, kiểm."""
            ctx.usage.add(Call("claude-sonnet-5-5", "anthropic_api", 9, 3))
            ctx.task.cancel()
            ctx.check()
            return ReviewResult(items=[dict(PASS)])

    h = harness(Cancelled())
    _, cid, final = h.run()
    assert final["status"]["state"] == State.CANCELED
    assert h.platform.read(f"{cid}/result") is None
    error = h.platform.read_json(f"{cid}/error.json")
    assert ContractSchema().errors("ErrorDocument", error) == []
    assert error["usage"]["calls"] == 1


def test_llm_usage_is_reported(harness):
    """ctx.llm dựng theo lượt; usage đi vào result và callback."""

    def factory(ctx):
        """LLM giả: ghi một lần gọi."""
        ctx.usage.add(Call("claude-sonnet-5-5", "anthropic_api", 9, 3, request_id="m1"))
        ctx.report_usage()
        return "llm-cua-luot"

    class UsesLlm:
        """Gọi LLM một lần."""

        def review(self, ctx):
            """Dùng ctx.llm."""
            assert ctx.llm == "llm-cua-luot"
            ctx.progress("scoring_progress", "Đã gọi AI")
            return ReviewResult(items=[{**PASS, "evidence": evidence()}])

    h = harness(UsesLlm(), llm_factory=factory)
    task_id, cid, _ = h.run(directLlm={"model": "claude-sonnet-5-5"})
    doc = h.platform.read_json(f"{cid}/result")
    assert doc["usage"]["byModel"][0]["requestIds"] == ["m1"]
    assert doc["items"][0]["model"] == "claude-sonnet-5-5"
    assert any("usage" in u.get("metadata", {}) for u in h.platform.updates(task_id))


def test_llm_without_factory_is_internal(harness):
    """Agent đòi LLM khi deployment không cấu hình LLM: FAILED AGT-001."""

    class NeedsLlm:
        """Đòi LLM."""

        def review(self, ctx):
            """Truy cập ctx.llm."""
            return ctx.llm

    h = harness(NeedsLlm())
    _, cid, final = h.run()
    assert final["status"]["state"] == State.FAILED
    assert h.platform.read_json(f"{cid}/error.json")["messageCode"] == "AGT-001"


def test_repos_are_fetched_and_listed_in_prompt(harness):
    """Kho mã (archiveV2) lấy về khi agent hỏi; task_prompt liệt kê đầu vào."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        info = tarfile.TarInfo("src/app.py")
        info.size = 3
        tf.addfile(info, io.BytesIO(b"x=1"))
    prompts = {}

    class Lister:
        """Ghi lại prompt (đường dẫn ảo) và nội dung kho."""

        def review(self, ctx):
            """Liệt kê đầu vào."""
            prompts["virtual"] = task_prompt(ctx, Path("/"))
            prompts["code"] = (ctx.repos[0] / "src" / "app.py").read_text()
            return ReviewResult(items=[{**PASS, "evidence": evidence()}])

    h = harness(Lister())
    repo = {
        "subsystemCode": "PH1",
        "repositoryPath": "nhom/kho",
        "commitV2": "a" * 40,
        "archiveV2": h.platform.put_object("kho.tar.gz", buf.getvalue()),
    }
    _, _, final = h.run(repositories=[repo])
    assert final["status"]["state"] == State.COMPLETED
    assert prompts["code"] == "x=1"
    assert "/inputs/urd/1-urd.md" in prompts["virtual"]
    assert "/repos/PH1" in prompts["virtual"]


def test_predict_only_agent_is_bridged(harness, tmp_path):
    """Agent cũ chỉ có predict: review mặc định gửi mô tả lượt, lấy items."""
    skill = tmp_path / "cu"
    skill.mkdir()
    (skill / "SKILL.md").write_text("---\nname: cu\n---\n", encoding="utf-8")

    class OldAgent(BaseAgent):
        """predict trả JSON có items."""

        def predict(self, text):
            """Trả một kết luận nếu thấy đường dẫn URD trong mô tả lượt."""
            assert "urd" in text
            return {"items": [{**PASS, "evidence": evidence()}]}

    h = harness(OldAgent(skill))
    _, cid, final = h.run()
    assert final["status"]["state"] == State.COMPLETED
    assert h.platform.read_json(f"{cid}/result")["items"][0]["criterionCode"] == "BM-01"
