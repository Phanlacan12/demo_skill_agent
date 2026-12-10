"""Logic gate và promote của pipeline.py, dùng registry giả (không gọi MLflow)."""

import pytest
from fakes import FakeRegistry, make_version

from pipeline import GATE, SkillPipeline, gate_failures
from skillops.config import Settings

PASS = {"accuracy": "0.95", "valid_json_rate": "1.0"}


def make_pipeline(registry):
    p = SkillPipeline.__new__(SkillPipeline)  # bỏ qua Singleton và MlflowClient thật
    p.settings, p.registry, p.data = Settings(), registry, "data/eval.jsonl"
    return p


@pytest.mark.parametrize(
    "score, failed",
    [
        ({"accuracy": 0.85, "valid_json_rate": 1.0}, []),
        ({"accuracy": 0.84, "valid_json_rate": 1.0}, ["accuracy"]),
        ({"accuracy": 1.0, "valid_json_rate": 0.99}, ["valid_json_rate"]),
        ({"accuracy": 0.5, "valid_json_rate": 0.5}, ["accuracy", "valid_json_rate"]),
    ],
)
def test_gate_failures(score, failed):
    assert gate_failures(score) == failed


def test_gate_thresholds():
    assert GATE == {"accuracy": 0.85, "valid_json_rate": 1.0}


def test_promote_requires_eval():
    reg = FakeRegistry([make_version(1)])
    assert make_pipeline(reg).promote(1) is False
    assert reg.alias_version is None


def test_promote_rejects_below_gate():
    reg = FakeRegistry([make_version(1, {"accuracy": "0.5", "valid_json_rate": "1.0"})])
    assert make_pipeline(reg).promote(1) is False
    assert reg.get(1).tags["stage"] == "rejected"
    assert reg.alias_version is None


def test_promote_first_version():
    reg = FakeRegistry([make_version(1, PASS)])
    assert make_pipeline(reg).promote(1) is True
    assert reg.alias_version == 1
    assert reg.get(1).status == "active"
    assert reg.get(1).tags["stage"] == "prod"


def test_promote_replaces_worse_prod():
    old = make_version(1, {"accuracy": "0.9", "valid_json_rate": "1.0", "stage": "prod"}, status="active")
    reg = FakeRegistry([old, make_version(2, PASS)], alias_version=1)
    assert make_pipeline(reg).promote(2) is True
    assert reg.alias_version == 2
    assert reg.get(1).status == "deprecated" and reg.get(1).tags["stage"] == "archived"


def test_promote_keeps_better_prod():
    best = make_version(1, {"accuracy": "1.0", "valid_json_rate": "1.0"}, status="active")
    reg = FakeRegistry([best, make_version(2, PASS)], alias_version=1)
    assert make_pipeline(reg).promote(2) is False
    assert reg.alias_version == 1
    assert reg.get(1).status == "active"


def test_promote_same_version_again_is_idempotent():
    reg = FakeRegistry([make_version(1, PASS, status="active")], alias_version=1)
    assert make_pipeline(reg).promote(1) is True
    assert reg.get(1).status == "active"
    assert ("set_status", 1, "deprecated") not in reg.calls
