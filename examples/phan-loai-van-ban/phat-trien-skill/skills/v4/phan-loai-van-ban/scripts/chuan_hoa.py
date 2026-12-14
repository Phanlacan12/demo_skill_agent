"""Chuẩn hóa văn bản trước khi so từ khóa."""

import re
import unicodedata


def chuan_hoa(text: str, tu_dien: dict[str, str] | None = None) -> str:
    """Unicode NFC, chữ thường, gộp khoảng trắng, thay từ nội bộ bằng từ chuẩn.

    Mọi khoảng trắng liên tiếp được gộp thành một dấu cách. `tu_dien` (lấy từ
    assets/bang-dinh-tuyen.json) là từ điển nội bộ của đơn vị: viết tắt và tên
    riêng (hệ thống, dự án) -> từ chuẩn, vd "sen vàng" -> "phần mềm".
    """
    text = unicodedata.normalize("NFC", text).lower()
    text = re.sub(r"\s+", " ", text).strip()
    for tu, chuan in (tu_dien or {}).items():
        tu = unicodedata.normalize("NFC", tu).lower()
        text = re.sub(rf"(?<!\w){re.escape(tu)}(?!\w)", chuan.lower(), text)
    return text
