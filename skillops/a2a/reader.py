"""Tệp đầu vào (bytes nguyên văn từ URL ký sẵn) → văn bản.

Không tin `format` của lệnh: theo hướng dẫn tích hợp, đuôi chưa có trong danh sách của nền tảng (vd `md`) hiện được
gửi với nhãn `zip`, và tên tệp gốc có thể không được gửi. Nhận dạng theo nội dung:
- ZIP có `word/document.xml` → docx, đọc bằng thư viện chuẩn (zipfile + ElementTree), không cần python-docx;
- còn lại phải là văn bản UTF-8 / UTF-16 có BOM (txt, md).
"""

from __future__ import annotations

import io
import unicodedata
import zipfile
from xml.etree import ElementTree

from skillops.a2a.domain import parse_failed, unsupported_format

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
MAX_XML_BYTES = 50 << 20  # word/document.xml sau giải nén: chặn tệp nén "bom"


def _docx_text(data: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            info = zf.getinfo("word/document.xml")
            too_big = info.file_size > MAX_XML_BYTES
            root = None if too_big else ElementTree.fromstring(zf.read(info))
    except (zipfile.BadZipFile, KeyError, ElementTree.ParseError, OSError):
        raise parse_failed("docx could not be read") from None
    if root is None:
        raise unsupported_format("docx body exceeds the size limit")
    paragraphs = []
    for p in root.iter(f"{W}p"):
        parts = []
        for node in p.iter():
            if node.tag == f"{W}t" and node.text:
                parts.append(node.text)
            elif node.tag == f"{W}tab":
                parts.append("\t")
            elif node.tag in (f"{W}br", f"{W}cr"):
                parts.append("\n")
        paragraphs.append("".join(parts))
    return "\n".join(paragraphs)


def _plain_text(data: bytes) -> str:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return data.decode("utf-16")
        except UnicodeDecodeError:
            raise parse_failed("text is not valid UTF-16") from None
    if b"\x00" in data[:8192]:
        raise unsupported_format("binary file is not supported")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise unsupported_format("text is not UTF-8") from None


def to_text(data: bytes) -> str:
    """bytes → văn bản Unicode NFC. Định dạng không hỗ trợ → unsupported_format; hỏng → parse_failed."""
    if data.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                is_docx = "word/document.xml" in zf.namelist()
        except zipfile.BadZipFile:
            raise parse_failed("zip container is damaged") from None
        if not is_docx:
            raise unsupported_format("zip file is not a docx document")
        text = _docx_text(data)
    elif data.startswith(b"%PDF") or data.startswith(b"\xd0\xcf\x11\xe0"):  # PDF, Word 97-2003 (.doc)
        raise unsupported_format("pdf / legacy doc is not supported")
    else:
        text = _plain_text(data)
    text = unicodedata.normalize("NFC", text).strip()
    if not text:
        raise parse_failed("document has no text")
    return text
