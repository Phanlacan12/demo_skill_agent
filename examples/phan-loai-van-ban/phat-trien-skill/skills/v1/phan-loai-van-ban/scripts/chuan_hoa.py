"""Chuẩn hóa văn bản trước khi so từ khóa."""


def chuan_hoa(text: str) -> str:
    """Chuyển về chữ thường, bỏ khoảng trắng hai đầu."""
    return text.lower().strip()
