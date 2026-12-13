"""AgentFactory + agent.runner, ví dụ doi-soat-yeu-cau (offline, dữ liệu mẫu)."""

import json
from dataclasses import replace
from pathlib import Path

import pytest
from conftest import ROOT

from skillops.agent import AgentFactory, AgentResult, SkillAgent
from skillops.config import AgentConfig, ConfigLoader
from skillops.evaluation import Evaluator

DOISOAT = ROOT / "examples" / "doi-soat-yeu-cau" / "phat-trien-skill"
DOISOAT_SKILLS = {v: DOISOAT / "skills" / v / "doi-soat-yeu-cau" for v in ("v1", "v2")}
SAMPLE = DOISOAT / "data" / "mau"

RUNNER = """
from skillops.agent import AgentResult


class Echo:
    def __init__(self, skill_dir, config, root=None):
        self.skill_dir, self.config, self.root = skill_dir, config, root

    def invoke(self, text):
        out = {"echo": text, "tag": TAG}
        return AgentResult(text, out, True, 0.0, 1)
"""


def make_skill(base: Path, tag: str) -> Path:
    """Thư mục skill tối thiểu có runner.py trả về `tag`."""
    base.mkdir(parents=True)
    (base / "SKILL.md").write_text("---\nname: s\n---\n", encoding="utf-8")
    (base / "scripts").mkdir()
    (base / "runner.py").write_text(f"TAG = {tag!r}\n" + RUNNER, encoding="utf-8")
    return base


# ---------- AgentFactory ----------
def test_factory_default_is_deepagent(skill_dir):
    """Không khai báo runner: vẫn là SkillAgent như cũ."""
    assert isinstance(AgentFactory().build(skill_dir, AgentConfig()), SkillAgent)


def test_factory_loads_runner_from_skill_dir(tmp_path):
    """runner nạp từ file trong thư mục skill, nhận config và root."""
    skill = make_skill(tmp_path / "v1", "v1")
    cfg = AgentConfig(runner="runner.py:Echo", options={"k": 1})
    agent = AgentFactory().build(skill, cfg, tmp_path)
    res = agent.invoke("xin chào")
    assert res.output == {"echo": "xin chào", "tag": "v1"}
    assert agent.root == tmp_path and agent.config.options == {"k": 1}
    assert not (skill / "__pycache__").exists()  # không làm bẩn version sẽ register


def test_factory_keeps_versions_apart(tmp_path):
    """Cùng tên file runner ở hai version: mỗi version chạy code của chính nó."""
    cfg = AgentConfig(runner="runner.py:Echo")
    a = AgentFactory().build(make_skill(tmp_path / "v1", "v1"), cfg)
    b = AgentFactory().build(make_skill(tmp_path / "v2", "v2"), cfg)
    assert a.invoke("x").output["tag"] == "v1"
    assert b.invoke("x").output["tag"] == "v2"


@pytest.mark.parametrize(
    "spec, error",
    [
        ("runner.py", "phải có dạng"),
        ("runner:Echo", "phải có dạng"),
        ("../ngoai.py:Echo", "không thấy"),
        ("khong_co.py:Echo", "không thấy"),
        ("runner.py:KhongCo", "không có"),
    ],
)
def test_factory_rejects_bad_runner(tmp_path, spec, error):
    """Sai cú pháp, file ngoài thư mục skill, thiếu lớp -> ValueError rõ ràng."""
    skill = make_skill(tmp_path / "v1", "v1")
    (tmp_path / "ngoai.py").write_text("class Echo: pass\n", encoding="utf-8")
    with pytest.raises(ValueError, match=error):
        AgentFactory().build(skill, AgentConfig(runner=spec))


def test_agent_tag_round_trip_keeps_runner_and_options():
    """Tag `agent` mang runner + options sang phía deploy."""
    cfg = AgentConfig(runner="runner.py:Echo", options={"replay": "data/r.json"})
    assert AgentConfig.from_tag(cfg.to_tag()) == cfg


def test_config_rejects_non_mapping_options(tmp_path):
    """agent.options phải là mapping."""
    path = tmp_path / "skillops.yaml"
    path.write_text(
        "skill: {name: s}\neval: {dataset: d.jsonl}\n"
        "agent: {runner: r.py:X, options: [1, 2]}\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="options"):
        ConfigLoader().load(path, env_file=False)


# ---------- ví dụ doi-soat-yeu-cau ----------
@pytest.fixture
def doisoat_cfg():
    """Config của ví dụ đối soát, trỏ vào dữ liệu mẫu (không phải dữ liệu dự án)."""
    cfg = ConfigLoader().load(DOISOAT / "skillops.yaml", env_file=False)
    agent = replace(
        cfg.agent, options={**cfg.agent.options, "replay": str(SAMPLE / "replay.json")}
    )
    return replace(
        cfg, agent=agent, eval=replace(cfg.eval, dataset=SAMPLE / "goldset.jsonl")
    )


def score(cfg, version):
    """Chấm một version của skill đối soát trên goldset mẫu."""
    ev = Evaluator(cfg)
    agent = AgentFactory().build(DOISOAT_SKILLS[version], cfg.agent, cfg.root)
    return ev.score_cases(agent, ev.load_cases(), DOISOAT_SKILLS[version])


def test_doisoat_runner_maps_labels(doisoat_cfg):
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
