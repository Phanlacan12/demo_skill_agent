"""EvalTracing: span gốc cho mỗi mẫu eval và assessment (điểm) trên trace."""

import json
from contextlib import contextmanager
from types import SimpleNamespace

import mlflow
import pytest

from skillops.config import EvalConfig
from skillops.evaluation import EvalCase, EvalTracing, ExactMatch, ValidJson

UNIT = "Phòng Kỹ thuật - CNTT"
ROW = {"text": "Báo cáo sự cố", "label": UNIT, "nhom": "co-tu-khoa"}
CASE = EvalCase("Báo cáo sự cố", UNIT, ROW)


class FakeAgent:
    """Agent giả: luôn trả đúng đơn vị; `seen` giữ các văn bản đã nhận."""

    def __init__(self):
        """Chưa nhận văn bản nào."""
        self.seen = []

    def invoke(self, text):
        """AgentResult tối thiểu."""
        self.seen.append(text)
        out = {"don_vi": UNIT}
        return SimpleNamespace(
            output=out,
            value=out,
            valid_json=True,
            latency_ms=12.0,
            text=json.dumps(out),
        )


@pytest.fixture
def logged(monkeypatch):
    """Thay các hàm ghi assessment / tag của mlflow bằng bản ghi lại."""
    rec = {"tags": [], "expectations": [], "feedback": []}
    monkeypatch.setattr(mlflow, "flush_trace_async_logging", lambda: None)
    usage = {"input_tokens": 1200, "output_tokens": 30, "total_tokens": 1230}
    monkeypatch.setattr(
        mlflow,
        "get_trace",
        lambda tid: SimpleNamespace(info=SimpleNamespace(token_usage=usage)),
    )
    monkeypatch.setattr(
        mlflow, "set_trace_tag", lambda t, k, v: rec["tags"].append((t, k, v))
    )
    monkeypatch.setattr(
        mlflow,
        "log_expectation",
        lambda **kw: rec["expectations"].append((kw["name"], kw["value"])),
    )
    monkeypatch.setattr(
        mlflow,
        "log_feedback",
        lambda **kw: rec["feedback"].append(
            (kw["name"], kw["value"], kw.get("rationale"))
        ),
    )
    return rec


def test_disabled_calls_agent_without_trace():
    """eval.trace=false: không span, không trace_id, add / flush không làm gì."""
    tracing = EvalTracing(EvalConfig(dataset="d"), enabled=False)
    result, trace_id = tracing.invoke(FakeAgent(), CASE)
    assert result.output == {"don_vi": UNIT} and trace_id is None
    tracing.add(trace_id, 1, CASE, {})
    assert tracing.flush([]) == 0


def test_invoke_creates_root_span(monkeypatch):
    """Bật trace: span gốc skill_agent, input theo tên cột, output là JSON trả lời."""
    spans = []

    @contextmanager
    def start_span(name, span_type=None, **_):
        span = SimpleNamespace(name=name, span_type=span_type, trace_id="tr-9")
        span.set_inputs = lambda v: setattr(span, "inputs", v)
        span.set_outputs = lambda v: setattr(span, "outputs", v)
        spans.append(span)
        yield span

    monkeypatch.setattr(mlflow, "start_span", start_span)
    tracing = EvalTracing(EvalConfig(dataset="d"))
    agent = FakeAgent()
    result, trace_id = tracing.invoke(agent, CASE)
    assert trace_id == "tr-9" and result.output == {"don_vi": UNIT}
    assert agent.seen == ["Báo cáo sự cố"] and len(spans) == 1
    root = spans[0]
    assert root.name == "skill_agent" and root.span_type == "AGENT"
    assert root.inputs == {"text": "Báo cáo sự cố"}
    assert root.outputs == {"don_vi": UNIT}


def test_span_inputs_multi_columns():
    """Nhiều cột input: mỗi cột một khóa của input span."""
    ev = EvalConfig(dataset="d", input_field=("tieu_de", "noi_dung"))
    case = EvalCase(json.dumps({"tieu_de": "a", "noi_dung": "b"}), None, {})
    assert EvalTracing(ev).span_inputs(case) == {"tieu_de": "a", "noi_dung": "b"}


def test_expectations_single_and_multi():
    """Một cột: tên cột đáp án; nhiều cột: từng khóa, bỏ khóa không có đáp án."""
    tracing = EvalTracing(EvalConfig(dataset="d"))
    assert tracing.expectations(CASE) == {"label": UNIT}
    multi = EvalCase("x", {"don_vi": UNIT, "do_khan": None}, {}, multi_expected=True)
    assert tracing.expectations(multi) == {"don_vi": UNIT}
    assert tracing.expectations(EvalCase("x")) == {}


def test_flush_logs_tags_expectation_feedback(logged):
    """flush: tag eval.index + goldset.nhom, expectation label, feedback mỗi scorer."""
    tracing = EvalTracing(EvalConfig(dataset="d"))
    row = {
        "accuracy": 1.0,
        "valid_json_rate": 0.0,
        "valid_json_rate_rationale": "x",
        "latency_ms": 12.0,
    }
    tracing.add("tr-1", 3, CASE, row)
    scorers = [ExactMatch("don_vi"), ValidJson()]
    assert tracing.flush(scorers) == 1
    assert ("tr-1", "eval.index", "3") in logged["tags"]
    assert ("tr-1", "goldset.nhom", "co-tu-khoa") in logged["tags"]
    assert not [t for t in logged["tags"] if t[1] in ("goldset.text", "goldset.label")]
    assert logged["expectations"] == [("label", UNIT)]
    assert logged["feedback"] == [
        ("accuracy", 1.0, None),
        ("valid_json_rate", 0.0, "x"),
        ("latency_ms", 12.0, None),
    ]
    assert not tracing.pending
    assert row["total_tokens"] == 1230 and row["input_tokens"] == 1200


@pytest.mark.usefixtures("logged")
def test_flush_failure_only_warns(monkeypatch):
    """Server lỗi khi ghi assessment: không ném lỗi, eval vẫn hợp lệ."""
    from mlflow.exceptions import MlflowException

    def boom(**_):
        raise MlflowException("no trace")

    monkeypatch.setattr(mlflow, "log_expectation", boom)
    tracing = EvalTracing(EvalConfig(dataset="d"))
    tracing.add("tr-1", 1, CASE, {"accuracy": 1.0})
    assert tracing.flush([ExactMatch("don_vi")]) == 0


def test_token_metrics():
    """Tổng token và token trung bình mỗi mẫu; không có token thì không có metric."""
    from skillops.evaluation import Evaluator

    rows = [
        {"input_tokens": 100, "output_tokens": 10, "total_tokens": 110},
        {"input_tokens": 300, "output_tokens": 30, "total_tokens": 330},
    ]
    assert Evaluator.token_metrics(rows) == {
        "input_tokens": 400.0,
        "output_tokens": 40.0,
        "total_tokens": 440.0,
        "tokens_per_sample": 220.0,
    }
    assert Evaluator.token_metrics([{"accuracy": 1}]) == {}
