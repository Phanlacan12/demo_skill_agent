"""Chuẩn hóa văn bản trước khi so từ khóa."""

import re
import unicodedata


def chuan_hoa(text: str) -> str:
    """Unicode NFC (dấu tiếng Việt dựng sẵn), chữ thường, gộp khoảng trắng.

    Mọi khoảng trắng liên tiếp được gộp thành một dấu cách.
    """
    text = unicodedata.normalize("NFC", text).lower()
    return re.sub(r"\s+", " ", text).strip()
