"""Scorer tự viết của ví dụ.

Khai báo trong skillops.yaml: {type: custom, target: "phan_loai_scorers:CoLyDo"}.
"""

from skillops.evaluation import Score, Scorer


class CoLyDo(Scorer):
    """1 nếu agent nêu được từ khóa đã khớp (không rơi vào đơn vị mặc định).

    Không cần đáp án nên chấm được cả mẫu goldset không có nhãn.
    """

    name = "co_ly_do"

    def score(self, result, case):
        """Đọc trường ly_do trong output JSON của skill."""
        if result.output is None:
            return Score(0.0, "không phải JSON")
        ly_do = str(result.output.get("ly_do", "")).strip()
        if not ly_do or ly_do.startswith("không khớp"):
            return Score(0.0, "dùng đơn vị mặc định")
        return Score(1.0)
