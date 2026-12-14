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


@pytest.mark.parametrize("version", ["v1", "v2", "v3", "v4"])
def test_skill_structure(version):
    """Mỗi bản có SKILL.md, script; SkillMeta đọc đúng tên và version."""
    d = SKILLS[version]
    assert (d / "SKILL.md").is_file()
    assert (d / "scripts" / "phan_loai.py").is_file()
    assert SkillMeta.from_dir(d).as_params() == {
        "skill_name": "phan-loai-van-ban",
        "skill_version": version[1:],
    }


@pytest.mark.parametrize("version", ["v1", "v2", "v3", "v4"])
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
    "version, unit", [("v2", "Văn phòng"), ("v3", "Phòng Kỹ thuật - CNTT")]
)
def test_v3_uses_internal_glossary(version, unit):
    """v3 thay từ nội bộ theo tu_dien của bảng định tuyến; v2 chưa có, về mặc định."""
    out = ScriptRunner.run(SKILLS[version], "Báo cáo tiến độ dự án   Sen Vàng tháng 11")
    assert out["don_vi"] == unit
    if version == "v3":
        assert out["ly_do"] == "phần mềm"


@pytest.mark.parametrize(
    "version, passes_gate", [("v1", False), ("v2", True), ("v3", True), ("v4", True)]
)
def test_goldset_accuracy_vs_gate(cfg, version, passes_gate, eval_rows):
    """v1 phải trượt gate trong skillops.yaml (kịch bản demo), v2 → v4 phải đạt."""
    acc = ScriptRunner.accuracy(SKILLS[version], eval_rows)
    assert (acc >= cfg.eval.gate["accuracy"]) is passes_gate


def test_v3_misses_only_unmatched_texts(eval_rows):
    """Script v3 đúng mọi văn bản có từ khóa, sai đúng 3 ca không khớp từ khóa."""
    wrong = [
        r["nhom"]
        for r in eval_rows
        if ScriptRunner.run(SKILLS["v3"], r["text"])["don_vi"] != r["label"]
    ]
    assert wrong == ["khong-tu-khoa"] * 3


def test_unmatched_group_needs_the_agent(eval_rows):
    """Nhóm khong-tu-khoa và doi-chung: script không khớp từ khóa nào (v4 dùng chung
    script với v3). Chỉ bước suy luận trong SKILL.md v4 (model thật) làm đúng
    khong-tu-khoa; doi-chung vẫn phải là Văn phòng."""
    for row in eval_rows:
        out = ScriptRunner.run(SKILLS["v4"], row["text"])
        no_match = out["ly_do"].startswith("không khớp")
        assert no_match is (row["nhom"] != "co-tu-khoa"), row["text"]
        assert (out["don_vi"] == row["label"]) is (row["nhom"] != "khong-tu-khoa")


def test_v4_only_changes_instructions():
    """v4 chỉ khác v3 ở SKILL.md, tài liệu tham khảo, mô tả schema.

    Script và bảng từ khóa giữ nguyên.
    """
    for rel in (
        "scripts/phan_loai.py",
        "scripts/chuan_hoa.py",
        "assets/bang-dinh-tuyen.json",
    ):
        v3 = (SKILLS["v3"] / rel).read_bytes()
        assert (SKILLS["v4"] / rel).read_bytes() == v3, rel
