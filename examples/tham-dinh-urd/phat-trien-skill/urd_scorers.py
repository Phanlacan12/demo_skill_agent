"""So kết quả của agent với skill bản md (chạy bằng Claude Code) trên cùng tài liệu.

Đáp án của goldset là `{mã tiêu chí: verdict}` do skill bản md cho; không phải nhãn của
người thẩm định, nên điểm cao nghĩa là "không chênh bản cũ", chưa phải "chấm đúng".
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from skillops.evaluation import Score, Scorer

HERE = Path(__file__).resolve().parent
RULES = HERE / "skills/v1/urd-audit/references/urd_checklist_rules.json"
OPPOSITE = {"pass", "fail"}


@cache
def main_rules() -> frozenset[str]:
    """Mã các tiêu chí mức Chính."""
    rules = json.loads(RULES.read_text(encoding="utf-8"))["rules"]
    return frozenset(r["rule_id"] for r in rules if r["level"] == "Chính")


@dataclass(frozen=True)
class SoSanh:
    """Hai bộ verdict trên cùng một tài liệu (cu: bản md, moi: agent)."""

    cu: dict[str, str]
    moi: dict[str, str]

    def khop(self, codes: frozenset[str] | None = None) -> float:
        """Tỉ lệ verdict giống nhau (4 lớp) trên `codes` hoặc mọi tiêu chí."""
        ids = [c for c in self.cu if codes is None or c in codes]
        same = sum(self.moi.get(c) == self.cu[c] for c in ids)
        return same / len(ids) if ids else 1.0

    @property
    def lat(self) -> list[str]:
        """Tiêu chí Chính bị lật Đạt <-> Không đạt."""
        return [
            c
            for c in sorted(main_rules() & set(self.cu))
            if {self.cu[c], self.moi.get(c)} == OPPOSITE
        ]

    @staticmethod
    def ket_luan(verdicts: dict[str, str]) -> str:
        """Kết luận chắc chắn dù các mục cần người kiểm tra được xác nhận ra sao."""
        fails = {c for c, v in verdicts.items() if v == "fail"}
        if fails & main_rules():
            return "KHÔNG ĐẠT"
        return "ĐẠT CÓ ĐIỀU KIỆN" if fails else "CHƯA KẾT LUẬN"

    @property
    def jaccard_loi_chinh(self) -> float:
        """Độ trùng của hai tập tiêu chí Chính Không đạt."""
        old, new = (
            {c for c, v in side.items() if v == "fail" and c in main_rules()}
            for side in (self.cu, self.moi)
        )
        return len(old & new) / len(old | new) if old | new else 1.0


class _SoVoiBanCu(Scorer):
    """Phần chung: dựng SoSanh từ câu trả lời A2A và đáp án."""

    def score(self, result, case):
        """None nếu mẫu không có đáp án; 0 điểm khớp nếu lượt chạy lỗi."""
        expected = case.expected
        if isinstance(expected, str):
            expected = json.loads(expected)
        if not expected:
            return None
        return self.measure(SoSanh(expected, (result.output or {}).get("verdicts", {})))

    def measure(self, so_sanh: SoSanh) -> Score:
        """Điểm của metric."""
        raise NotImplementedError


class KhopChinh(_SoVoiBanCu):
    """Tỉ lệ khớp trên các tiêu chí mức Chính."""

    name = "khop_chinh"

    def measure(self, so_sanh: SoSanh) -> Score:
        """Khớp 4 lớp."""
        return Score(so_sanh.khop(main_rules()))


class LatChinh(_SoVoiBanCu):
    """Tỉ lệ tiêu chí Chính bị lật Đạt <-> Không đạt (càng thấp càng tốt)."""

    name = "lat_chinh"

    def measure(self, so_sanh: SoSanh) -> Score:
        """Số lật / số tiêu chí Chính."""
        lat = so_sanh.lat
        return Score(len(lat) / len(main_rules()), ", ".join(lat) or "không lật")


class CungKetLuan(_SoVoiBanCu):
    """1 nếu kết luận cuối giống bản md."""

    name = "cung_ket_luan"

    def measure(self, so_sanh: SoSanh) -> Score:
        """So kết luận suy từ verdict."""
        cu, moi = map(so_sanh.ket_luan, (so_sanh.cu, so_sanh.moi))
        return Score(float(cu == moi), f"cũ {cu}, mới {moi}")
