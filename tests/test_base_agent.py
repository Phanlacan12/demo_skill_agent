"""BaseAgent, AgentFactory + agent.class, ví dụ doi-soat-yeu-cau (offline)."""

import json
from dataclasses import replace
from pathlib import Path

import pytest
from conftest import ROOT

from skillops.agent import AgentFactory, AgentResult, BaseAgent, Prediction, SkillAgent
from skillops.config import AgentConfig, ConfigLoader
from skillops.evaluation import Evaluator

DOISOAT = ROOT / "examples" / "doi-soat-yeu-cau" / "phat-trien-skill"
DOISOAT_SKILLS = {v: DOISOAT / "skills" / v / "doi-soat-yeu-cau" for v in ("v1", "v2")}
SAMPLE = DOISOAT / "data" / "mau"

AGENT = """
from skillops.agent import BaseAgent


class Echo(BaseAgent):
    def predict(self, text):
        return {"echo": text, "tag": TAG}


class KhongKeThua:
    def invoke(self, text):
        return text
"""


def make_skill(base: Path, tag: str) -> Path:
    """Thư mục skill tối thiểu có scripts/agent.py trả về `tag`."""
    base.mkdir(parents=True)
    (base / "SKILL.md").write_text("---\nname: s\n---\n", encoding="utf-8")
    (base / "scripts").mkdir()
    (base / "scripts" / "agent.py").write_text(
        f"TAG = {tag!r}\n" + AGENT, encoding="utf-8"
    )
    return base


# ---------- AgentFactory ----------
def test_factory_default_is_deepagent(skill_dir):
    """Không khai báo class: vẫn là SkillAgent, và SkillAgent cũng là BaseAgent."""
    agent = AgentFactory().build(skill_dir, AgentConfig())
    assert isinstance(agent, SkillAgent) and isinstance(agent, BaseAgent)


def test_factory_loads_agent_class_from_skill_dir(tmp_path):
    """Lớp con BaseAgent nạp từ file trong skill; invoke của base dựng AgentResult."""
    skill = make_skill(tmp_path / "v1", "v1")
    cfg = AgentConfig(cls="scripts/agent.py:Echo", options={"k": 1})
    agent = AgentFactory().build(skill, cfg, tmp_path)
    res = agent.invoke("xin chào")
    assert isinstance(res, AgentResult) and res.valid_json and res.steps == 1
    assert res.output == {"echo": "xin chào", "tag": "v1"}
    assert agent.root == tmp_path and agent.config.options == {"k": 1}
    assert not list(skill.rglob("__pycache__"))  # không làm bẩn version sẽ register


def test_factory_keeps_versions_apart(tmp_path):
    """Cùng tên file agent ở hai version: mỗi version chạy code của chính nó."""
    cfg = AgentConfig(cls="scripts/agent.py:Echo")
    a = AgentFactory().build(make_skill(tmp_path / "v1", "v1"), cfg)
    b = AgentFactory().build(make_skill(tmp_path / "v2", "v2"), cfg)
    assert a.invoke("x").output["tag"] == "v1"
    assert b.invoke("x").output["tag"] == "v2"


@pytest.mark.parametrize(
    "spec, error",
    [
        ("scripts/agent.py", "phải có dạng"),
        ("scripts/agent:Echo", "phải có dạng"),
        ("../ngoai.py:Echo", "không thấy"),
        ("khong_co.py:Echo", "không thấy"),
        ("scripts/agent.py:KhongCo", "không có"),
        ("scripts/agent.py:KhongKeThua", "kế thừa skillops.BaseAgent"),
    ],
)
def test_factory_rejects_bad_agent_class(tmp_path, spec, error):
    """Sai cú pháp, file ngoài skill, thiếu lớp, không kế thừa -> ValueError."""
    skill = make_skill(tmp_path / "v1", "v1")
    (tmp_path / "ngoai.py").write_text("class Echo: pass\n", encoding="utf-8")
    with pytest.raises(ValueError, match=error):
        AgentFactory().build(skill, AgentConfig(cls=spec))


def test_agent_tag_round_trip_keeps_class_and_options():
    """Tag `agent` mang class + options sang phía deploy."""
    cfg = AgentConfig(cls="scripts/agent.py:Echo", options={"replay": "data/r.json"})
    assert AgentConfig.from_tag(cfg.to_tag()) == cfg


def test_base_agent_cannot_override_invoke():
    """invoke là phần base (FINAL): lớp con chỉ được hiện thực predict."""

    def echo(_self, text):
        """predict / invoke giả: trả lại văn bản."""
        return text

    with pytest.raises(TypeError, match="invoke"):
        # tạo lớp con ghi đè invoke (như `class Sai(BaseAgent)`): phải bị chặn
        type("Sai", (BaseAgent,), {"predict": echo, "invoke": echo})


def test_base_agent_text_and_prediction(tmp_path):
    """predict trả str: base tách JSON; Prediction mang số bước."""

    class Text(BaseAgent):
        """Agent trả câu trả lời dạng chữ."""

        def predict(self, text):
            return Prediction(f'trả lời: {{"x": "{text}"}}', steps=3)

    (tmp_path / "SKILL.md").write_text("---\nname: s\n---\n", encoding="utf-8")
    res = Text(tmp_path).invoke("a")
    assert res.output == {"x": "a"} and res.steps == 3 and res.text.startswith("trả")
    with pytest.raises(ValueError, match="SKILL.md"):
        Text(tmp_path / "khong-co")


def test_config_yaml_class_key(tmp_path):
    """Khóa `class` trong YAML thành AgentConfig.cls."""
    path = tmp_path / "skillops.yaml"
    path.write_text(
        "skill: {name: s}\neval: {dataset: d.jsonl}\n"
        "agent: {class: scripts/a.py:A}\n",
        encoding="utf-8",
    )
    assert ConfigLoader().load(path, env_file=False).agent.cls == "scripts/a.py:A"


def test_config_rejects_non_mapping_options(tmp_path):
    """agent.options phải là mapping."""
    path = tmp_path / "skillops.yaml"
    path.write_text(
        "skill: {name: s}\neval: {dataset: d.jsonl}\n"
        "agent: {class: r.py:X, options: [1, 2]}\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="options"):
        ConfigLoader().load(path, env_file=False)


# ---------- ví dụ doi-soat-yeu-cau ----------
@pytest.fixture
def doisoat_cfg():
    """Config của ví dụ đối soát, trỏ vào dữ liệu mẫu (không phải dữ liệu dự án)."""
    cfg = ConfigLoader().load(DOISOAT / "skillops-text.yaml", env_file=False)
    agent = replace(
        cfg.agent,
        model="offline",
        options={**cfg.agent.options, "replay": str(SAMPLE / "replay.json")},
    )
    return replace(
        cfg, agent=agent, eval=replace(cfg.eval, dataset=SAMPLE / "goldset.jsonl")
    )


def score(cfg, version):
    """Chấm một version của skill đối soát trên goldset mẫu."""
    ev = Evaluator(cfg)
    agent = AgentFactory().build(DOISOAT_SKILLS[version], cfg.agent, cfg.root)
    return ev.score_cases(agent, ev.load_cases(), DOISOAT_SKILLS[version])


def test_doisoat_agent_maps_labels(doisoat_cfg):
    """Nhãn của skill (Thiếu, Mâu thuẫn...) được đổi sang nhãn goldset."""
    agent = AgentFactory().build(
        DOISOAT_SKILLS["v1"], doisoat_cfg.agent, doisoat_cfg.root
    )
    res = agent.invoke(json.dumps({"srs_id": "S-004"}))
    assert isinstance(res, AgentResult) and res.valid_json
    assert res.output["status"] == "Chưa làm" and res.output["raw_status"] == "Thiếu"
    unknown = agent.invoke("S-999").output
    assert unknown["status"] == "Cần người kiểm tra"


def test_doisoat_v2_adversarial_catches_more(doisoat_cfg):
    """v2 có bước kiểm tra ngược: bỏ lọt Sai lệch ít hơn, phạt ít hơn v1."""
    rows1, m1 = score(doisoat_cfg, "v1")
    _, m2 = score(doisoat_cfg, "v2")
    assert m1["miss_rate_sai_lech"] == 1.0  # 3 ca Sai lệch đều bị cho qua
    assert m2["miss_rate_sai_lech"] == pytest.approx(
        1 / 3
    )  # S-008 heuristic không bắt được
    assert m2["expected_cost"] < m1["expected_cost"]
    assert m2["diem_an_toan"] > m1["diem_an_toan"]
    assert m1["file_recall"] == 1.0
    assert len(rows1) == 8


def test_doisoat_gate(doisoat_cfg):
    """Gate của ví dụ chặn v1 và cho v2 qua trên dữ liệu mẫu."""
    ev = Evaluator(doisoat_cfg)
    _, m1 = score(doisoat_cfg, "v1")
    _, m2 = score(doisoat_cfg, "v2")
    assert "miss_rate_sai_lech" in ev.gate.failures(m1)
    assert ev.gate.failures(m2) == []


def test_doisoat_replay_run(doisoat_cfg, tmp_path):
    """replay:<model>: eval phát lại srs_code.json của lần chạy skill (chay_skill.py)
    ứng với script của version; chưa chạy thì báo lệnh cần chạy."""
    offline = AgentFactory().build(
        DOISOAT_SKILLS["v1"], doisoat_cfg.agent, doisoat_cfg.root
    )
    agent = replace(
        doisoat_cfg.agent,
        model="replay:claude-cli:sonnet",
        options={**doisoat_cfg.agent.options, "runs_dir": str(tmp_path)},
    )
    with pytest.raises(FileNotFoundError, match="chay_skill.py"):
        AgentFactory().build(DOISOAT_SKILLS["v1"], agent, doisoat_cfg.root)
    run = (
        tmp_path
        / f"claude-cli-sonnet-{offline.scripts_hash('claude-cli:sonnet')}"
        / "srs_code.json"
    )
    rows = list(
        json.loads((SAMPLE / "replay.json").read_text(encoding="utf-8")).values()
    )
    run.parent.mkdir(parents=True)
    run.write_text(json.dumps({"rows": rows}, ensure_ascii=False), encoding="utf-8")
    v1 = AgentFactory().build(DOISOAT_SKILLS["v1"], agent, doisoat_cfg.root)
    v2 = AgentFactory().build(DOISOAT_SKILLS["v2"], agent, doisoat_cfg.root)
    assert v1.run_file("claude-cli:sonnet") == v2.run_file("claude-cli:sonnet") == run
    res = v1.invoke(json.dumps({"srs_id": "S-004"}))
    assert res.output["status"] == "Chưa làm" and res.output["raw_status"] == "Thiếu"
    with pytest.raises(RuntimeError, match="chạy thật"):
        v1.run_skill([{"srs_id": "S-004"}])


def test_doisoat_claude_cli_llm(tmp_path):
    """Chế độ claude-cli: gọi lệnh `claude -p` (ở đây là script giả), đọc
    structured_output và chi phí, lần gọi lại lấy từ cache."""
    from skillops.agent import load_file_module

    mod = load_file_module(DOISOAT_SKILLS["v2"] / "scripts" / "doi_soat_agent.py")
    log_file = tmp_path / "calls.txt"
    fake = tmp_path / "claude"
    fake.write_text(
        "#!/bin/sh\n"
        f'echo "$@" >> {log_file}\n'
        "cat > /dev/null\n"
        'echo \'{"is_error": false, "result": "", "total_cost_usd": 0.02,'
        ' "structured_output": {"status": "Khớp"}}\'\n',
        encoding="utf-8",
    )
    fake.chmod(0o755)
    llm = mod.ClaudeCliLLM("sonnet", tmp_path / "cache", "SYS", {"cli_path": str(fake)})
    schema = {"type": "object"}
    assert llm.call("hỏi", "tool", schema) == {"status": "Khớp"}
    assert llm.last_cost_usd == 0.02
    assert llm.call("hỏi", "tool", schema) == {"status": "Khớp"}
    assert llm.last_cost_usd == 0.0  # lấy từ cache
    args = log_file.read_text(encoding="utf-8").splitlines()
    assert len(args) == 1 and "--model sonnet" in args[0]
    assert "--json-schema" in args[0] and "--no-session-persistence" in args[0]
    with pytest.raises(RuntimeError, match="lỗi"):
        mod.ClaudeCliLLM.parse('{"is_error": true, "result": "Not logged in"}')
