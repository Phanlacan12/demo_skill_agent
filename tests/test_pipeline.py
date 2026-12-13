"""Gate, promote và các bước của SkillOps với registry / evaluator giả."""

import pytest
from conftest import SKILLS
from fakes import FakeEvaluator, FakeRegistry, VersionFactory

from skillops.agent import SkillAgent
from skillops.config import AGENT_TAG, AgentConfig
from skillops.evaluation import EvalOutcome, Evaluator, Gate
from skillops.pipeline import SkillOps

# eval --version ghi eval_run_id và agent đã eval lên version
EVALUATED = {"eval_run_id": "r", AGENT_TAG: AgentConfig().to_tag()}
PASS = {"accuracy": "0.95", "valid_json_rate": "1.0", **EVALUATED}
make_version = VersionFactory.make


def make_ops(cfg, registry, metrics=None):
    """SkillOps với registry giả và evaluator giả (giữ gate thật của config)."""
    gate = Gate.from_config(cfg.eval.gate, cfg.eval.compare_metric)
    metrics = metrics or {"accuracy": 1.0, "valid_json_rate": 1.0}
    return SkillOps(cfg, registry=registry, evaluator=FakeEvaluator(gate, metrics))


# ---------- Gate ----------
@pytest.mark.parametrize(
    "score, failed",
    [
        ({"accuracy": 0.70, "valid_json_rate": 1.0}, []),
        ({"accuracy": 0.69, "valid_json_rate": 1.0}, ["accuracy"]),
        ({"accuracy": 1.0, "valid_json_rate": 0.99}, ["valid_json_rate"]),
        ({"accuracy": 0.5, "valid_json_rate": 0.5}, ["accuracy", "valid_json_rate"]),
        # thiếu metric cũng là không đạt
        ({"accuracy": 1.0}, ["valid_json_rate"]),
    ],
)
def test_gate_failures(cfg, score, failed):
    """Metric dưới ngưỡng hoặc thiếu đều không đạt."""
    assert Gate.from_config(cfg.eval.gate).failures(score) == failed


def test_gate_min_max():
    """Ngưỡng {min, max}; khóa lạ -> lỗi."""
    gate = Gate.from_config(
        {"latency_p50_ms": {"max": 100}, "accuracy": {"min": 0.5, "max": 1}}
    )
    assert gate.failures({"latency_p50_ms": 50, "accuracy": 0.7}) == []
    assert gate.failures({"latency_p50_ms": 150, "accuracy": 0.4}) == [
        "latency_p50_ms",
        "accuracy",
    ]
    assert gate.as_dict() == {
        "latency_p50_ms": {"max": 100.0},
        "accuracy": {"min": 0.5, "max": 1.0},
    }
    with pytest.raises(ValueError, match="min/max"):
        Gate.from_config({"x": {"tren": 1}})


def test_gate_comes_from_config(cfg):
    """Gate của SkillOps lấy từ cfg.eval.gate."""
    strict = cfg.with_overrides(eval={"gate": {"accuracy": 0.99}})
    assert make_ops(strict, FakeRegistry()).gate.metrics == ["accuracy"]


def test_skillops_is_singleton_per_config(cfg):
    """Cùng config: một instance; config khác: phải reset trước."""
    ops = make_ops(cfg, FakeRegistry())
    assert SkillOps(cfg) is ops
    with pytest.raises(RuntimeError, match="config khác"):
        SkillOps(cfg.with_overrides(skill={"alias": "staging"}))


# ---------- promote ----------
def test_promote_requires_eval(cfg):
    """Version chưa chấm không được promote."""
    reg = FakeRegistry([make_version(1)])
    assert make_ops(cfg, reg).promote(1) is False
    assert reg.alias_version is None


def test_promote_rejects_below_gate(cfg):
    """Dưới gate: stage=rejected, không lên alias."""
    tags = {"accuracy": "0.5", "valid_json_rate": "1.0", **EVALUATED}
    reg = FakeRegistry([make_version(1, tags)])
    assert make_ops(cfg, reg).promote(1) is False
    assert reg.get(1).tags["stage"] == "rejected"


def test_promote_requires_agent_tag(cfg):
    """Có metric nhưng thiếu tag agent (không qua eval --version): không promote."""
    tags = {"accuracy": "0.95", "valid_json_rate": "1.0", "eval_run_id": "r"}
    reg = FakeRegistry([make_version(1, tags)])
    assert make_ops(cfg, reg).promote(1) is False
    assert reg.alias_version is None
    assert reg.alias_version is None


def test_promote_first_version(cfg):
    """Chưa có bản prod: bản đạt gate lên luôn."""
    reg = FakeRegistry([make_version(1, PASS)])
    assert make_ops(cfg, reg).promote(1) is True
    assert reg.alias_version == 1
    assert reg.get(1).status == "active"
    assert reg.get(1).tags["stage"] == "prod"


def test_promote_replaces_worse_prod(cfg):
    """Bản mới tốt hơn thay bản prod; bản cũ thành deprecated / archived."""
    old_tags = {"accuracy": "0.9", "valid_json_rate": "1.0", "stage": "prod"}
    old = make_version(1, old_tags, status="active")
    reg = FakeRegistry([old, make_version(2, PASS)], alias_version=1)
    assert make_ops(cfg, reg).promote(2) is True
    assert reg.alias_version == 2
    assert reg.get(1).status == "deprecated"
    assert reg.get(1).tags["stage"] == "archived"


def test_promote_keeps_better_prod(cfg):
    """Bản mới kém hơn theo compare_metric: giữ bản prod."""
    best_tags = {"accuracy": "1.0", "valid_json_rate": "1.0"}
    best = make_version(1, best_tags, status="active")
    reg = FakeRegistry([best, make_version(2, PASS)], alias_version=1)
    assert make_ops(cfg, reg).promote(2) is False
    assert reg.alias_version == 1
    assert reg.get(1).status == "active"


def test_promote_without_compare_metric_replaces_better_prod(cfg):
    """Không có compare_metric: đạt gate là thay."""
    best_tags = {"accuracy": "1.0", "valid_json_rate": "1.0"}
    best = make_version(1, best_tags, status="active")
    reg = FakeRegistry([best, make_version(2, PASS)], alias_version=1)
    no_compare = cfg.with_overrides(eval={"compare_metric": None})
    assert make_ops(no_compare, reg).promote(2) is True
    assert reg.alias_version == 2


def test_promote_with_empty_gate_needs_eval_run(cfg):
    """Gate rỗng: chỉ cần đã chấm (có eval_run_id)."""
    no_gate = cfg.with_overrides(eval={"gate": {}, "compare_metric": None})
    reg = FakeRegistry([make_version(1), make_version(2, EVALUATED)])
    ops = make_ops(no_gate, reg)
    assert ops.promote(1) is False
    assert ops.promote(2) is True


def test_promote_same_version_again_is_idempotent(cfg):
    """Promote lại bản đang prod không làm nó thành deprecated."""
    reg = FakeRegistry([make_version(1, PASS, status="active")], alias_version=1)
    assert make_ops(cfg, reg).promote(1) is True
    assert reg.get(1).status == "active"
    assert ("set_status", 1, "deprecated") not in reg.calls


# ---------- register / eval_version / run_all ----------
def test_register_tags_candidate(cfg):
    """register gắn skill_version, source_dir, stage=candidate."""
    reg = FakeRegistry()
    assert make_ops(cfg, reg).register("skills/v3/phan-loai-van-ban") == 1
    assert reg.get(1).tags == {
        "skill_version": "3",
        "source_dir": "skills/v3/phan-loai-van-ban",
        "stage": "candidate",
    }


def test_eval_version_writes_metrics_to_tags(cfg, skill_dir):
    """eval_version ghi metric (làm tròn), eval_run_id và agent đã eval."""
    reg = FakeRegistry([make_version(1)], pull_dir=skill_dir)
    ops = make_ops(cfg, reg, {"accuracy": 0.923456, "valid_json_rate": 1.0})
    assert ops.eval_version(1) == "run-1"
    assert reg.get(1).tags == {
        "accuracy": "0.9235",
        "valid_json_rate": "1.0",
        "eval_run_id": "run-1",
        AGENT_TAG: cfg.agent.to_tag(),
    }
    assert AgentConfig.from_tag(reg.get(1).tags[AGENT_TAG]) == cfg.agent
    _, target = ops.evaluator.calls[0]
    assert target.target == "registry"
    assert target.params["skill_uri"] == "skills:/phan-loai-van-ban/1"


def test_eval_outcome_passed():
    """passed: không metric nào trượt gate."""
    assert EvalOutcome("r", {}, [], []).passed is True
    assert EvalOutcome("r", {}, [], ["accuracy"]).passed is False


def test_run_all(cfg, skill_dir):
    """register + eval + promote lên alias."""
    reg = FakeRegistry(pull_dir=skill_dir)
    assert make_ops(cfg, reg).run_all(skill_dir) is True
    assert reg.alias_version == 1


def test_run_all_blocked_by_gate(cfg, skill_dir):
    """Metric dưới gate: run_all trả False, không lên alias."""
    reg = FakeRegistry(pull_dir=skill_dir)
    ops = make_ops(cfg, reg, {"accuracy": 0.5, "valid_json_rate": 1.0})
    assert ops.run_all(skill_dir) is False
    assert reg.alias_version is None


# ---------- Evaluator: chấm thật bằng agent offline, không ghi MLflow ----------
@pytest.mark.parametrize(
    "version, passes", [("v1", False), ("v2", True), ("v3", True), ("v4", True)]
)
def test_evaluator_scores_example_skills(cfg, version, passes):
    """v1 trượt gate, v2 → v4 đạt; đủ metric của các scorer trong YAML."""
    ev = Evaluator(cfg)
    agent = SkillAgent(SKILLS[version], cfg.agent)
    rows, metrics = ev.score_cases(agent, ev.load_cases())
    assert set(metrics) == {
        "valid_json_rate",
        "accuracy",
        "schema_valid",
        "co_ly_do",
        "latency_p50_ms",
    }
    assert metrics["valid_json_rate"] == 1.0 and metrics["schema_valid"] == 1.0
    assert (not ev.gate.failures(metrics)) is passes
    assert len(rows) == 17
    assert {"inputs", "expected", "output", "accuracy", "latency_ms"} <= set(rows[0])


def test_evaluator_v3_misses_only_unmatched_texts(cfg):
    """v3 (agent offline) đúng hết trừ 3 ca không khớp từ khóa: 14/17."""
    ev = Evaluator(cfg)
    rows, metrics = ev.score_cases(SkillAgent(SKILLS["v3"], cfg.agent), ev.load_cases())
    assert metrics["accuracy"] == pytest.approx(14 / 17)
    nhom = {c.inputs: c.row["nhom"] for c in ev.load_cases()}
    assert {nhom[r["inputs"]] for r in rows if r["accuracy"] < 1} == {"khong-tu-khoa"}
