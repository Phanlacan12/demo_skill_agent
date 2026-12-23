"""So kết quả của agent A2A với skill doc-audit bản gốc (run_audit.py) trên cùng tài
liệu.

Đáp án của goldset là `{mã tiêu chí: verdict hợp đồng}` do bản gốc cho; không phải nhãn
của
người thẩm định, nên điểm cao nghĩa là "không chênh bản gốc", chưa phải "chấm đúng".
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cache
from pathlib import Path

import yaml

from skillops.evaluation import Score, Scorer

HERE = Path(__file__).resolve().parent
CHECKLISTS = HERE / "skills/v1/doc-audit/assets/checklists"
SERIOUS = ("critical", "high")
OPPOSITE = {"pass", "fail"}
# trạng thái của doc-audit -> verdict của hợp đồng (khớp scripts/doc_audit_agent.py)
STATUS_TO_VERDICT = {
    "PASS": "pass",
    "FAIL": "fail",
    "MISSING": "fail",
    "NA": "na",
    "NEEDS_REVIEW": "needs_human",
}


@cache
def severities() -> dict[str, str]:
    """{mã tiêu chí: severity} của checklist c4-arch-checklist-96."""
    out: dict[str, str] = {}
    for path in sorted(CHECKLISTS.glob("*.yaml")):
        for c in yaml.safe_load(path.read_text(encoding="utf-8")).get("criteria") or []:
            out[str(c["id"])] = str(c["severity"])
    if (
        not out
    ):  # không đọc được checklist thì mọi chỉ số "nghiêm trọng" thành 1.0 vô nghĩa
        raise FileNotFoundError(f"Không thấy checklist ở {CHECKLISTS}")
    return out


def serious() -> frozenset[str]:
    """Mã các tiêu chí mức critical / high."""
    return frozenset(c for c, s in severities().items() if s in SERIOUS)


def ket_luan(verdicts: dict[str, str]) -> str:
    """Kết luận chung theo luật AuditReport.compute_verdict (không tính ngoại lệ)."""
    sev = severities()
    fails = {sev.get(c) for c, v in verdicts.items() if v == "fail"}
    review = {sev.get(c) for c, v in verdicts.items() if v == "needs_human"}
    if "critical" in fails:
        return "FAIL"
    if "high" in fails or review & set(SERIOUS):
        return "PASS_WITH_CONDITIONS"
    return "PASS"


@dataclass(frozen=True)
class SoSanh:
    """Hai bộ verdict trên cùng một bộ tài liệu (cu: bản gốc, moi: agent)."""

    cu: dict[str, str]
    moi: dict[str, str]

    def khop(self, codes: frozenset[str] | None = None) -> float:
        """Tỉ lệ verdict giống nhau trên `codes` hoặc mọi tiêu chí của đáp án."""
        ids = [c for c in self.cu if codes is None or c in codes]
        same = sum(self.moi.get(c) == self.cu[c] for c in ids)
        return same / len(ids) if ids else 1.0

    @property
    def lat(self) -> list[str]:
        """Tiêu chí critical / high bị lật pass <-> fail."""
        return [
            c
            for c in sorted(serious() & set(self.cu))
            if {self.cu[c], self.moi.get(c)} == OPPOSITE
        ]


class _SoVoiBanGoc(Scorer):
    """Phần chung: dựng SoSanh từ câu trả lời A2A và đáp án."""

    def score(self, result, case):
        """None nếu mẫu không có đáp án; lượt chạy lỗi thì không có verdict nào (0 điểm
        khớp).
        """
        expected = case.expected
        if isinstance(expected, str):
            import json

            expected = json.loads(expected)
        if not expected:
            return None
        return self.measure(SoSanh(expected, (result.output or {}).get("verdicts", {})))

    def measure(self, so_sanh: SoSanh) -> Score:
        """Điểm của metric."""
        raise NotImplementedError


class KhopNghiemTrong(_SoVoiBanGoc):
    """Tỉ lệ khớp trên các tiêu chí critical / high."""

    name = "khop_nghiem_trong"

    def measure(self, so_sanh: SoSanh) -> Score:
        """Khớp verdict."""
        return Score(so_sanh.khop(serious()))


class LatNghiemTrong(_SoVoiBanGoc):
    """Tỉ lệ tiêu chí critical / high bị lật pass <-> fail (càng thấp càng tốt)."""

    name = "lat_nghiem_trong"

    def measure(self, so_sanh: SoSanh) -> Score:
        """Số lật / số tiêu chí critical, high có trong đáp án."""
        lat = so_sanh.lat
        n = len(serious() & set(so_sanh.cu)) or 1
        return Score(len(lat) / n, ", ".join(lat) or "không lật")


class CungKetLuan(_SoVoiBanGoc):
    """1 nếu kết luận chung (PASS / PASS_WITH_CONDITIONS / FAIL) giống bản gốc."""

    name = "cung_ket_luan"

    def measure(self, so_sanh: SoSanh) -> Score:
        """So kết luận suy từ verdict."""
        cu, moi = ket_luan(so_sanh.cu), ket_luan(so_sanh.moi)
        return Score(float(cu == moi), f"gốc {cu}, agent {moi}")
