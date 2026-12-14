"""Phân loại một văn bản đến theo assets/bang-dinh-tuyen.json, in một dòng JSON.

    python scripts/phan_loai.py --text "Báo cáo sự cố phần mềm eOffice"
    {"don_vi": "Phòng Kỹ thuật - CNTT", "ly_do": "sự cố, phần mềm"}

Python tự thêm thư mục scripts/ (chứa file này) vào sys.path khi chạy script, nên
import được chuan_hoa nằm cạnh.
"""

import argparse
import json
import sys
from pathlib import Path

from chuan_hoa import chuan_hoa

SKILL_DIR = Path(__file__).resolve().parent.parent


def phan_loai(text: str, bang: dict) -> dict:
    """Đơn vị có nhiều từ khóa khớp nhất; không khớp từ nào thì đơn vị mặc định."""
    t = chuan_hoa(text, bang.get("tu_dien"))
    ket_qua = [
        (dv["ten"], [k for k in dv["tu_khoa"] if chuan_hoa(k) in t])
        for dv in bang["don_vi"]
    ]
    # bằng nhau: max giữ đơn vị đứng trước
    ten, khop = max(ket_qua, key=lambda x: len(x[1]))
    if not khop:
        return {"don_vi": bang["mac_dinh"], "ly_do": "không khớp, dùng mặc định"}
    return {"don_vi": ten, "ly_do": ", ".join(khop)}


def main() -> int:
    """Đọc --text, in kết quả phân loại dạng JSON."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--text", required=True, help="trích yếu hoặc nội dung văn bản")
    a = ap.parse_args()
    bang_file = SKILL_DIR / "assets" / "bang-dinh-tuyen.json"
    bang = json.loads(bang_file.read_text(encoding="utf-8"))
    print(json.dumps(phan_loai(a.text, bang), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
