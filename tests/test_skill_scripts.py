"""Chạy trực tiếp script của từng bản skill trong ví dụ trên goldset của ví dụ."""

import json
import subprocess
import sys
import unicodedata

import pytest
from conftest import SKILLS

from skillops.evaluation import SkillMeta


class ScriptRunner:
    """Chạy scripts/phan_loai.py của một bản skill như agent làm."""

    @staticmethod
    def run(skill_dir, text):
        """Chạy script với --text, trả JSON in ra stdout."""
        proc = subprocess.run(
            [
                sys.executable,
                "-B",  # không ghi __pycache__ vào thư mục skill, như agent chạy
                str(skill_dir / "scripts" / "phan_loai.py"),
                "--text",
                text,
            ],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
        return json.loads(proc.stdout)

    @classmethod
    def accuracy(cls, skill_dir, rows):
        """Tỉ lệ đúng don_vi trên các dòng goldset."""
        hits = [cls.run(skill_dir, r["text"])["don_vi"] == r["label"] for r in rows]
        return sum(hits) / len(rows)


@pytest.mark.parametrize("version", ["v1", "v2", "v3"])
def test_skill_structure(version):
    """Mỗi bản có SKILL.md, script; SkillMeta đọc đúng tên và version."""
    d = SKILLS[version]
    assert (d / "SKILL.md").is_file()
    assert (d / "scripts" / "phan_loai.py").is_file()
    assert SkillMeta.from_dir(d).as_params() == {
        "skill_name": "phan-loai-van-ban",
        "skill_version": version[1:],
    }


@pytest.mark.parametrize("version", ["v1", "v2", "v3"])
def test_output_matches_schema(version):
    """Output có đủ trường bắt buộc của schema, mọi giá trị là chuỗi."""
    schema_file = SKILLS[version] / "assets" / "output-schema.json"
    schema = json.loads(schema_file.read_text(encoding="utf-8"))
    out = ScriptRunner.run(SKILLS[version], "Báo cáo sự cố phần mềm eOffice")
    assert set(schema.get("required", [])) <= set(out)
    assert all(isinstance(v, str) for v in out.values())


def test_unmatched_text_falls_back_to_default(skill_dir):
    """Không khớp từ khóa nào: đơn vị mặc định trong bảng định tuyến."""
    table_file = skill_dir / "assets" / "bang-dinh-tuyen.json"
    table = json.loads(table_file.read_text(encoding="utf-8"))
    out = ScriptRunner.run(skill_dir, "xyz không có từ khóa nào")
    assert out == {"don_vi": table["mac_dinh"], "ly_do": "không khớp, dùng mặc định"}


def test_v3_normalizes_unicode_and_spaces(skill_dir):
    """v3 chuẩn hóa Unicode (NFD) và khoảng trắng trước khi khớp."""
    text = unicodedata.normalize("NFD", "BÁO   CÁO  sự cố\tphần mềm")
    assert ScriptRunner.run(skill_dir, text)["don_vi"] == "Phòng Kỹ thuật - CNTT"


@pytest.mark.parametrize(
    "version, passes_gate", [("v1", False), ("v2", True), ("v3", True)]
)
def test_goldset_accuracy_vs_gate(cfg, version, passes_gate, eval_rows):
    """v1 phải trượt gate trong skillops.yaml (kịch bản demo), v2 và v3 phải đạt."""
    acc = ScriptRunner.accuracy(SKILLS[version], eval_rows)
    assert (acc >= cfg.eval.gate["accuracy"]) is passes_gate


def test_v3_is_perfect_on_goldset(eval_rows):
    """v3 đúng 100%."""
    assert ScriptRunner.accuracy(SKILLS["v3"], eval_rows) == 1.0
