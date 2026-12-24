"""Kiểm chứng bằng chứng: trích dẫn của LLM phải có nguyên văn trong tài liệu, vị trí do
code xác định.

So khớp sau khi chuẩn hoá (bỏ dấu, lowercase, gộp khoảng trắng, bỏ ký tự định dạng
markdown như | * `), nên khác biệt về dấu câu định dạng/xuống dòng không làm hỏng việc
khớp, nhưng diễn giải lại hay sửa chữ thì không khớp. Cho phép "..." trong trích dẫn để
nối các đoạn liên tiếp CÙNG một section, theo đúng thứ tự.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from src.parsers.doc_parser import FIGURE_BLOCK, DocTree, normalize
from src.parsers.sizing_parser import SizingInput

FIGURE_LOCATION_TAG = "(mô tả tự động)"
MIN_QUOTE_CHARS = (
    8  # trích dẫn ngắn hơn (sau chuẩn hoá) coi như không đủ làm bằng chứng
)
MAX_QUOTE_CHARS = 300
_FORMAT_CHARS = re.compile(r"[|*`#>\"“”‘’'_]+")
_ELLIPSIS = re.compile(r"\.{3,}|…")


def canon(text: str) -> str:
    return re.sub(r"\s+", " ", _FORMAT_CHARS.sub(" ", normalize(text))).strip()


def keyword_in(keyword: str, canon_text: str) -> bool:
    """Từ khoá ngắn (<= 3 ký tự: dr, api, rto...) phải khớp nguyên từ để tránh match
    nhầm ("dr" trong "address")."""
    k = canon(keyword)
    if not k:
        return False
    if len(k) <= 3:
        return (
            re.search(rf"(?<![a-z0-9]){re.escape(k)}(?![a-z0-9])", canon_text)
            is not None
        )
    return k in canon_text


def keyword_count(keyword: str, canon_text: str) -> int:
    """Số lần từ khoá xuất hiện (cùng quy tắc khớp với keyword_in)."""
    k = canon(keyword)
    if not k:
        return 0
    if len(k) <= 3:
        return len(re.findall(rf"(?<![a-z0-9]){re.escape(k)}(?![a-z0-9])", canon_text))
    return canon_text.count(k)


@dataclass(frozen=True)
class Passage:
    location: str
    canon: str


class DocIndex:
    """Các đoạn văn của một tài liệu kèm vị trí, để tìm trích dẫn và từ khoá."""

    def __init__(self, document: str, passages: list[tuple[str, str]]):
        self.document = document
        self.passages = [
            Passage(loc, canon(text)) for loc, text in passages if text and text.strip()
        ]

    @classmethod
    def from_tree(cls, document: str, tree: DocTree) -> DocIndex:
        """Mỗi section một đoạn; khối mô tả hình (FIGURE_BLOCK) tách thành đoạn riêng,
        vị trí "<section> › Hình n (mô tả tự động)" -> bằng chứng lấy từ hình luôn lộ rõ
        là do máy đọc.
        """
        passages = [("(tiêu đề tài liệu)", tree.title)]
        for path, title, text in [
            ("(đầu tài liệu)", "", tree.root.text),
            *((s.path, s.title, s.text) for s in tree.iter_sections()),
        ]:
            for m in FIGURE_BLOCK.finditer(text):
                passages.append(
                    (f"{path} › Hình {m.group(1)} {FIGURE_LOCATION_TAG}", m.group(0))
                )
            passages.append((path, f"{title}\n{FIGURE_BLOCK.sub(' ', text)}".strip()))
        return cls(document, passages)

    @classmethod
    def from_sizing(cls, inp: SizingInput) -> DocIndex:
        """Mỗi dòng bảng là một đoạn (vị trí Sheet!rowN, khớp SizingParam.location);
        thêm cả bảng làm đoạn dự phòng."""
        row_passages, table_passages = [], []
        for md in inp.raw_tables_md:
            lines = md.splitlines()
            name = lines[0].strip("* ") if lines else "?"
            table_passages.append((name, md))
            # lines[1] = dòng tiêu đề (row1), lines[2] = |---|, lines[3:] = row2...
            body = [lines[1]] + lines[3:] if len(lines) > 2 else lines[1:]
            row_passages += [
                (f"{name}!row{i}", line) for i, line in enumerate(body, start=1)
            ]
        return cls("sizing", row_passages + table_passages)

    def locate(self, quote: str) -> str | None:
        """Vị trí đầu tiên chứa trích dẫn (theo thứ tự đoạn), hoặc None nếu không có
        nguyên văn trong tài liệu."""
        fragments = [canon(p) for p in _ELLIPSIS.split(quote)]
        fragments = [f for f in fragments if f]
        if sum(len(f) for f in fragments) < MIN_QUOTE_CHARS:
            return None
        for p in self.passages:
            pos = 0
            for f in fragments:
                pos = p.canon.find(f, pos)
                if pos < 0:
                    break
                pos += len(f)
            else:
                return p.location
        return None

    def keyword_hits(self, keywords: list[str], limit: int = 3) -> dict[str, list[str]]:
        """từ khoá -> các vị trí có xuất hiện (tối đa `limit`)."""
        hits: dict[str, list[str]] = {}
        for kw in keywords:
            locs = [p.location for p in self.passages if keyword_in(kw, p.canon)]
            if locs:
                hits[kw] = list(dict.fromkeys(locs))[:limit]
        return hits
