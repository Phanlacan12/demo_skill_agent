"""Scorer của skill đối soát, theo bộ chỉ số trong eval/src/eval.py của skill.

skillops lấy trung bình điểm các mẫu làm metric của run, và bỏ qua mẫu trả None.
Nhờ vậy các tỷ lệ "trên một nhóm" viết được thành scorer từng mẫu:

- miss_rate_sai_lech: chỉ chấm mẫu gold = Sai lệch; 1 nếu skill cho qua (Khớp /
  Khớp một phần) -> trung bình = tỷ lệ bỏ lọt Sai lệch;
- expected_cost: điểm phạt theo penalty_matrix.json -> trung bình = Expected Cost.

Khai báo trong skillops.yaml:
    - {type: custom, target: "doisoat_scorers:DungNhan"}
    - {type: custom, target: "doisoat_scorers:ChiPhiPhat",
       args: {matrix: data/penalty_matrix.json}}
"""

from __future__ import annotations

import json
from pathlib import Path

from skillops.evaluation import Score, Scorer

LABELS_5 = ["Khớp", "Khớp một phần", "Sai lệch", "Chưa làm", "Cần người kiểm tra"]
PASS_LABELS = {"Khớp", "Khớp một phần"}
FAIL_LABELS = {"Sai lệch", "Chưa làm"}
HERE = Path(__file__).resolve().parent


def _pred(result) -> str | None:
    """Nhãn skill trả về (đã đổi sang bộ nhãn goldset trong runner)."""
    return (result.output or {}).get("status")


def _gold(case) -> str | None:
    """Nhãn đúng; nhãn ngoài 5 nhãn chấm được (Ngoài phạm vi...) -> None."""
    return case.expected if case.expected in LABELS_5 else None


class DungNhan(Scorer):
    """accuracy: 1 nếu nhãn skill trùng nhãn chuyên gia."""

    name = "accuracy"

    def score(self, result, case):
        """Mẫu không có nhãn chấm được thì bỏ qua."""
        gold = _gold(case)
        if gold is None:
            return None
        return Score(float(_pred(result) == gold), f"{_pred(result)} / gold {gold}")


class BoLotSaiLech(Scorer):
    """miss_rate_sai_lech: trên mẫu gold = Sai lệch, tỷ lệ skill cho qua (Khớp, KMP)."""

    name = "miss_rate_sai_lech"

    def score(self, result, case):
        """Không phải mẫu Sai lệch -> None (không tính)."""
        if _gold(case) != "Sai lệch":
            return None
        return float(_pred(result) in PASS_LABELS)


class BoLotKhongDat(Scorer):
    """miss_rate_khong_dat: trên mẫu gold Sai lệch / Chưa làm, tỷ lệ skill cho qua."""

    name = "miss_rate_khong_dat"

    def score(self, result, case):
        """Chỉ chấm mẫu gold không đạt."""
        if _gold(case) not in FAIL_LABELS:
            return None
        return float(_pred(result) in PASS_LABELS)


class BaoOan(Scorer):
    """false_rejection_rate: trên mẫu gold Khớp / KMP, tỷ lệ skill báo không đạt."""

    name = "false_rejection_rate"

    def score(self, result, case):
        """Chỉ chấm mẫu gold đạt."""
        if _gold(case) not in PASS_LABELS:
            return None
        return float(_pred(result) not in PASS_LABELS)


class ChiPhiPhat(Scorer):
    """expected_cost: điểm phạt (0-10) theo ma trận phạt [dự đoán][gold]."""

    name = "expected_cost"

    def __init__(
        self, matrix: str = "data/penalty_matrix.json", name: str | None = None
    ):
        """matrix: penalty_matrix.json của skill (tương đối: theo thư mục file này)."""
        path = Path(matrix)
        path = path if path.is_absolute() else HERE / path
        self.matrix = json.loads(path.read_text(encoding="utf-8"))["matrix"]
        self.name = name or self.name

    def cost(self, result, case) -> float | None:
        """Điểm phạt của một mẫu; None nếu gold / dự đoán ngoài ma trận."""
        gold, pred = _gold(case), _pred(result)
        if gold is None or pred not in self.matrix:
            return None
        return float(self.matrix[pred].get(gold, 0))

    def score(self, result, case):
        """Điểm phạt kèm lý do."""
        value = self.cost(result, case)
        if value is None:
            return None
        return Score(value, f"dự đoán {_pred(result)}, gold {_gold(case)}")


class DiemAnToan(ChiPhiPhat):
    """diem_an_toan = 1 - phạt/10: cao hơn là tốt hơn, dùng làm compare_metric."""

    name = "diem_an_toan"

    def score(self, result, case):
        """1 = không bị phạt, 0 = lỗi nặng nhất."""
        value = self.cost(result, case)
        return None if value is None else 1.0 - value / 10.0


class FileDanChung(Scorer):
    """file_recall: tỷ lệ file trong dẫn chứng của chuyên gia mà skill cũng chỉ ra."""

    name = "file_recall"

    @staticmethod
    def _files(evidence) -> set[str]:
        """Tên file (bỏ thư mục gốc khác nhau giữa các lần chạy)."""
        return {
            Path(str(e.get("file", ""))).name for e in evidence or [] if e.get("file")
        }

    def score(self, result, case):
        """Không có dẫn chứng gold hoặc skill không ghi dẫn chứng -> None."""
        gold = self._files(case.row.get("gold_evidence"))
        pred = self._files((result.output or {}).get("evidence"))
        if not gold or not pred:
            return None
        return len(gold & pred) / len(gold)
