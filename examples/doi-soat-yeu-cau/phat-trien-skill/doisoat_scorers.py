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
    """Nhãn skill trả về (đã đổi sang bộ nhãn goldset trong agent)."""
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


# ---------- eval.mode: a2a (v3 trở đi) ----------
# Một mẫu = một lượt A2A (nhiều yêu cầu); đáp án {mã yêu cầu: nhãn goldset}. Nhãn của
# agent lấy từ đầu `reason` của ItemResult ("Mâu thuẫn. ..."), đổi sang bộ nhãn goldset.
# Điểm của mẫu là trung bình trên các yêu cầu thuộc nhóm của chỉ số; cùng tên metric với
# bản text nên so được v1, v2 với v3 trên MLflow.
A2A_LABEL = {
    "Khớp một phần": "Khớp một phần",  # trước "Khớp": so tiền tố dài trước
    "Khớp": "Khớp",
    "Mâu thuẫn": "Sai lệch",
    "Thiếu": "Chưa làm",
    "Chưa chấm": "Cần người kiểm tra",
}


def a2a_labels(result) -> dict[str, str]:
    """{criterionCode: nhãn goldset} của lượt A2A; mục không có nhãn (Chưa xét) bị
    bỏ.
    """
    doc = (result.output or {}).get("result") or {}
    out = {}
    for item in doc.get("items") or []:
        reason = str(item.get("reason") or "")
        for raw, label in A2A_LABEL.items():
            if reason.startswith(raw + "."):
                out[str(item.get("criterionCode"))] = label
                break
    return out


class _A2A(Scorer):
    """Phần chung: áp `one(dự đoán, gold)` cho từng yêu cầu của đáp án, lấy trung
    bình.
    """

    name = ""

    def one(self, pred: str | None, gold: str) -> float | None:
        """Điểm một yêu cầu; None: không thuộc nhóm của chỉ số."""
        raise NotImplementedError

    def score(self, result, case):
        """Trung bình trên các yêu cầu tính được; không có thì None."""
        expected = case.expected
        if isinstance(expected, str):
            expected = json.loads(expected)
        if not isinstance(expected, dict):
            return None
        pred = a2a_labels(result)
        values = [
            v
            for code, gold in expected.items()
            if gold in LABELS_5 and (v := self.one(pred.get(code), gold)) is not None
        ]
        if not values:
            return None
        wrong = sorted(c for c, g in expected.items() if pred.get(c) != g)
        return Score(
            sum(values) / len(values), f"lệch nhãn: {', '.join(wrong) or 'không'}"
        )


class DungNhanA2A(_A2A):
    """accuracy: tỷ lệ yêu cầu có nhãn trùng nhãn chuyên gia."""

    name = "accuracy"

    def one(self, pred, gold):
        """1 nếu trùng."""
        return float(pred == gold)


class BoLotSaiLechA2A(_A2A):
    """miss_rate_sai_lech: trên yêu cầu gold Sai lệch, tỷ lệ agent cho qua."""

    name = "miss_rate_sai_lech"

    def one(self, pred, gold):
        """Chỉ yêu cầu gold Sai lệch."""
        return float(pred in PASS_LABELS) if gold == "Sai lệch" else None


class BoLotKhongDatA2A(_A2A):
    """miss_rate_khong_dat: như trên, cho cả Sai lệch và Chưa làm."""

    name = "miss_rate_khong_dat"

    def one(self, pred, gold):
        """Chỉ yêu cầu gold không đạt."""
        return float(pred in PASS_LABELS) if gold in FAIL_LABELS else None


class BaoOanA2A(_A2A):
    """false_rejection_rate: trên yêu cầu gold Khớp / KMP, tỷ lệ agent báo không đạt."""

    name = "false_rejection_rate"

    def one(self, pred, gold):
        """Chỉ yêu cầu gold đạt."""
        return float(pred not in PASS_LABELS) if gold in PASS_LABELS else None


class ChiPhiPhatA2A(_A2A):
    """expected_cost: điểm phạt trung bình (0-10) theo penalty_matrix.json."""

    name = "expected_cost"

    def __init__(
        self, matrix: str = "data/penalty_matrix.json", name: str | None = None
    ):
        """matrix: penalty_matrix.json của skill (tương đối: theo thư mục file này)."""
        path = Path(matrix)
        path = path if path.is_absolute() else HERE / path
        self.matrix = json.loads(path.read_text(encoding="utf-8"))["matrix"]
        self.name = name or self.name

    def one(self, pred, gold):
        """Không có nhãn (Chưa xét, lượt lỗi): phạt như agent cho qua (Khớp), vì người
        dùng không được cảnh báo gì về yêu cầu đó."""
        row = self.matrix.get(pred) or self.matrix["Khớp"]
        return float(row.get(gold, 0))


class DiemAnToanA2A(ChiPhiPhatA2A):
    """diem_an_toan = 1 - phạt/10: cao hơn là tốt hơn (compare_metric)."""

    name = "diem_an_toan"

    def one(self, pred, gold):
        """1 = không bị phạt."""
        return 1.0 - super().one(pred, gold) / 10.0
