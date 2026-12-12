"""Che dữ liệu cá nhân và nhận dấu độ mật — nghĩa vụ của agent theo hợp đồng A2A agent-a2a/v1.

Nền tảng giao tài liệu nguyên văn, không che hộ. Card khai `masking: {by: agent, kinds: [EMAIL, PHONE]}` nên agent
phải che trước khi gửi AI và trước khi trích dẫn (`evidence.quote`). Tài liệu mang dấu MẬT thì không gửi AI:
báo `secret_document` / `MASK-001`, `deleteOriginal: true`.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

MASKS = (
    ("EMAIL", re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")),
    # số di động / cố định Việt Nam: 0xxxxxxxxx hoặc +84xxxxxxxxx, cho phép dấu cách / chấm / gạch giữa các chữ số
    ("PHONE", re.compile(r"(?<![\w+])(?:\+?84|0)(?:[\s.-]?\d){8,10}(?!\d)")),
)
KINDS = tuple(kind for kind, _ in MASKS)

# Dấu độ mật đóng trên văn bản (Luật Bảo vệ bí mật nhà nước): MẬT, TỐI MẬT, TUYỆT MẬT — một dòng riêng, viết hoa,
# thường ở đầu văn bản; hoặc dòng "Độ mật: ...".
SECRET_STAMP = re.compile(r"^[\W_]*(TUYỆT MẬT|TỐI MẬT|MẬT)[\W_]*$")
SECRET_FIELD = re.compile(r"^\W*độ mật\s*[:：]\s*(tuyệt mật|tối mật|mật)\b", re.IGNORECASE)
HEAD_LINES = 20


@dataclass
class Masker:
    """masker = Masker(); masker("liên hệ a@b.vn") → "liên hệ [EMAIL]"; masker.counts = {"EMAIL": 1, ...}."""

    counts: dict[str, int] = field(default_factory=dict)

    def __call__(self, text: str) -> str:
        for kind, rx in MASKS:
            text, n = rx.subn(f"[{kind}]", text)
            self.counts[kind] = self.counts.get(kind, 0) + n
        return text

    @property
    def total(self) -> int:
        return sum(self.counts.values())


def secret_mark(text: str, head_lines: int = HEAD_LINES) -> str | None:
    """Dấu độ mật ở các dòng đầu văn bản (vd "TUYỆT MẬT"), không có → None.

    Chỉ xét dòng đứng riêng (hoặc "Độ mật: ..."), không bắt chữ "mật" trong câu như "bảo vệ bí mật nhà nước".
    """
    lines = [ln.strip() for ln in unicodedata.normalize("NFC", text).splitlines() if ln.strip()]
    for line in lines[:head_lines]:
        if m := SECRET_STAMP.match(line):
            return m.group(1)
        if m := SECRET_FIELD.match(line):
            return m.group(1).upper()
    return None
