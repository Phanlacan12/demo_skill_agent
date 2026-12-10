"""Chạy trực tiếp script của từng bản skill trên goldset data/eval.jsonl."""

import json
import subprocess
import sys

import pytest
from conftest import SKILLS

from pipeline import GATE, skill_meta


def run_script(skill_dir, text):
    proc = subprocess.run(
        [sys.executable, str(skill_dir / "scripts" / "phan_loai.py"), "--text", text],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def accuracy(skill_dir, rows):
    return sum(run_script(skill_dir, r["text"])["don_vi"] == r["label"] for r in rows) / len(rows)


@pytest.mark.parametrize("version", ["v1", "v2", "v3"])
def test_skill_structure(version):
    d = SKILLS[version]
    assert (d / "SKILL.md").is_file()
    assert (d / "scripts" / "phan_loai.py").is_file()
    assert skill_meta(d) == {"skill_name": "phan-loai-van-ban", "skill_version": version[1:]}


@pytest.mark.parametrize("version", ["v1", "v2", "v3"])
def test_output_matches_schema(version):
    schema = json.loads((SKILLS[version] / "assets" / "output-schema.json").read_text(encoding="utf-8"))
    out = run_script(SKILLS[version], "Báo cáo sự cố phần mềm eOffice")
    assert set(schema.get("required", [])) <= set(out)
    assert all(isinstance(v, str) for v in out.values())


def test_unmatched_text_falls_back_to_default(skill_dir):
    bang = json.loads((skill_dir / "assets" / "bang-dinh-tuyen.json").read_text(encoding="utf-8"))
    out = run_script(skill_dir, "xyz không có từ khóa nào")
    assert out == {"don_vi": bang["mac_dinh"], "ly_do": "không khớp, dùng mặc định"}


def test_v3_normalizes_unicode_and_spaces(skill_dir):
    import unicodedata

    text = unicodedata.normalize("NFD", "BÁO   CÁO  sự cố\tphần mềm")
    assert run_script(skill_dir, text)["don_vi"] == "Phòng Kỹ thuật - CNTT"


@pytest.mark.parametrize("version, passes_gate", [("v1", False), ("v2", True), ("v3", True)])
def test_goldset_accuracy_vs_gate(version, passes_gate, eval_rows):
    """v1 phải trượt gate (kịch bản demo), v2 và v3 phải đạt."""
    assert (accuracy(SKILLS[version], eval_rows) >= GATE["accuracy"]) is passes_gate


def test_v3_is_perfect_on_goldset(eval_rows):
    assert accuracy(SKILLS["v3"], eval_rows) == 1.0
