"""Định tuyến tài liệu dài: chọn section liên quan cho từng tiêu chí, bằng code, không
embedding.

Tài liệu vừa giới hạn `max_doc_chars` thì vẫn gửi nguyên văn (đọc hết, phát hiện "không
đề cập" tốt nhất). Tài liệu dài hơn (LLD vài trăm trang) thì mỗi tiêu chí chỉ đọc các
section được chọn, kèm mục lục đầy đủ.

Điểm của một section cho một tiêu chí (cộng dồn):
- BM25 theo `keywords` + `section_keywords` của tiêu chí trên nội dung section (đã bỏ
  dấu, lowercase). Mỗi từ khoá (cả cụm như "co che retry") là một term; idf thấp với từ
  có ở khắp nơi.
- Từ khoá xuất hiện trong đường dẫn tiêu đề: cộng thêm idf * TITLE_BOOST (tiêu đề nói
  lên chủ đề cả section).
- `look_in` (tên mục nên xem, VD "Thiết kế API, Xử lý lỗi") khớp đường dẫn tiêu đề: so
  khớp mờ theo từ, có trọng số idf của từ trong tiêu đề, nên "Thiết kế" (có ở mọi tiêu
  đề) gần như không tính, còn "API" thì quyết định.
Section được chọn theo khớp tiêu đề mà nội dung riêng gần như trống (chỉ là tiêu đề
chương) -> lấy các section con.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

from src.checklist.evidence import canon, keyword_count
from src.checklist.models import Criterion
from src.parsers.doc_parser import DocTree

K1, B = 1.2, 0.75
TITLE_BOOST = 2.0
LOOK_IN_BOOST = 4.0
LOOK_IN_MIN_OVERLAP = (
    0.6  # tỷ lệ (theo idf) từ của tên mục look_in có trong đường dẫn tiêu đề
)
THIN_SECTION_CHARS = (
    500  # section được chọn mà nội dung riêng ngắn hơn -> lấy thêm section con
)
ROOT_PATH = "(đầu tài liệu)"
_WORD = re.compile(r"[a-z0-9]+")


@dataclass
class Unit:
    """Một section (nội dung riêng, không gồm section con) trong thứ tự tài liệu."""

    order: int
    path: str
    level: int
    title: str
    text: str  # nguyên văn để đưa vào prompt
    canon_body: str  # tiêu đề + nội dung, đã chuẩn hoá
    canon_path: str
    descendants: list[int] = field(default_factory=list)

    @property
    def chars(self) -> int:
        return len(self.text) + len(self.path) + 8


@dataclass
class Route:
    criterion_id: str
    units: list[int]  # theo thứ tự tài liệu
    scores: dict[int, float]
    chars: int
    strong: bool = (
        False  # có section chứa từ khoá của tiêu chí (không chỉ khớp tên mục look_in)
    )
    picked: list[int] = field(
        default_factory=list
    )  # section do model phụ chọn (định tuyến dự phòng)


class SectionIndex:
    def __init__(self, tree: DocTree):
        self.tree = tree
        self.units: list[Unit] = []
        if tree.root.text.strip():
            self.units.append(
                Unit(
                    0,
                    ROOT_PATH,
                    1,
                    ROOT_PATH,
                    tree.root.text,
                    canon(tree.root.text),
                    "",
                )
            )
        stack: list[tuple[int, int]] = []  # (level, unit idx) để gán con cháu
        for s in tree.iter_sections():
            idx = len(self.units)
            self.units.append(
                Unit(
                    idx,
                    s.path,
                    s.level,
                    s.title,
                    s.text,
                    canon(f"{s.title}\n{s.text}"),
                    canon(s.path),
                )
            )
            while stack and stack[-1][0] >= s.level:
                stack.pop()
            for _, anc in stack:
                self.units[anc].descendants.append(idx)
            stack.append((s.level, idx))
        self.n = len(self.units)
        self.avg_len = (
            (sum(len(u.canon_body) for u in self.units) / self.n) if self.n else 1.0
        )
        self._df: dict[str, int] = {}
        words = [set(_WORD.findall(u.canon_path)) for u in self.units]
        self._title_idf = (
            {
                w: math.log(1 + self.n / sum(1 for ws in words if w in ws))
                for w in set().union(*words)
            }
            if words
            else {}
        )

    # -- chấm điểm
    def _idf(self, term: str) -> float:
        if term not in self._df:
            self._df[term] = sum(
                1 for u in self.units if keyword_count(term, u.canon_body)
            )
        df = self._df[term]
        return math.log(1 + (self.n - df + 0.5) / (df + 0.5))

    def _look_in_match(self, phrase_words: list[str], unit: Unit) -> float:
        if not phrase_words or not unit.canon_path:
            return 0.0
        present = set(_WORD.findall(unit.canon_path))
        total = sum(self._title_idf.get(w, math.log(1 + self.n)) for w in phrase_words)
        hit = sum(self._title_idf.get(w, 0.0) for w in phrase_words if w in present)
        return hit / total if total else 0.0

    def score(self, c: Criterion) -> tuple[dict[int, float], set[int]]:
        """-> (điểm theo section, các section có chứa từ khoá)."""
        terms = list(
            dict.fromkeys(
                canon(k) for k in [*c.keywords, *c.section_keywords] if canon(k)
            )
        )
        phrases = [
            _WORD.findall(canon(p)) for p in re.split(r"[,;]", c.look_in) if p.strip()
        ]
        scores: dict[int, float] = {}
        kw_units: set[int] = set()
        for u in self.units:
            s = 0.0
            norm = K1 * (1 - B + B * len(u.canon_body) / self.avg_len)
            for t in terms:
                tf = keyword_count(t, u.canon_body)
                if tf:
                    kw_units.add(u.order)
                    idf = self._idf(t)
                    s += idf * tf * (K1 + 1) / (tf + norm)
                    if keyword_count(t, u.canon_path):
                        s += idf * TITLE_BOOST
            best = max((self._look_in_match(p, u) for p in phrases), default=0.0)
            if best >= LOOK_IN_MIN_OVERLAP:
                s += LOOK_IN_BOOST * best
            if s > 0:
                scores[u.order] = s
        return scores, kw_units

    # -- chọn section
    def route(
        self, c: Criterion, top_k: int, max_chars: int, picks: list[int] | None = None
    ) -> Route:
        """`picks`: section do model phụ chọn (định tuyến dự phòng) -> được lấy trước,
        rồi mới tới theo điểm."""
        scores, kw_units = self.score(c)
        chosen: list[int] = []
        used = 0

        def add(i: int) -> bool:
            nonlocal used
            if i in chosen:
                return True
            if used + self.units[i].chars > max_chars and chosen:
                return False
            chosen.append(i)
            used += self.units[i].chars
            return True

        ranked = [
            *[i for i in picks or [] if 0 <= i < self.n],
            *sorted(scores, key=lambda i: -scores[i])[:top_k],
        ]
        for i in dict.fromkeys(ranked):
            if not add(i):
                break
            u = self.units[i]
            if (
                len(u.text) < THIN_SECTION_CHARS
            ):  # tiêu đề chương: nội dung nằm ở section con
                for d in sorted(u.descendants, key=lambda d: -scores.get(d, 0.0)):
                    if not add(d):
                        break
        # luôn kèm phần đầu tài liệu nếu ngắn: thường chứa phạm vi, tên hệ thống
        if (
            self.units
            and self.units[0].path == ROOT_PATH
            and self.units[0].chars < 3_000
        ):
            add(0)
        return Route(
            c.id,
            sorted(chosen),
            scores,
            used,
            strong=bool(kw_units),
            picked=[i for i in picks or [] if i in chosen],
        )

    # -- hiển thị
    def toc(self, max_chars: int, summaries: dict[int, str] | None = None) -> str:
        """Mục lục đầy đủ; có `summaries` và vừa max_chars thì kèm tóm tắt từng section,
        quá dài thì chỉ tiêu đề, rồi chỉ giữ các cấp nông hơn."""
        sections = [u for u in self.units if u.path != ROOT_PATH]
        if summaries:
            text = "\n".join(
                f"{'  ' * (u.level - 1)}- {u.title}"
                + (f" — {summaries[u.order]}" if summaries.get(u.order) else "")
                for u in sections
            )
            if len(text) <= max_chars:
                return text
        for depth in (99, 3, 2, 1):
            lines = [
                f"{'  ' * (u.level - 1)}- {u.title}"
                for u in sections
                if u.level <= depth
            ]
            text = "\n".join(lines)
            if len(text) <= max_chars:
                return text + (
                    "" if depth == 99 else f"\n(chỉ hiện tiêu đề đến cấp {depth})"
                )
        return text[:max_chars] + "\n…"

    def render_units(self, units: list[int]) -> str:
        return "\n\n".join(
            f"### {self.units[i].path}\n{self.units[i].text}".rstrip()
            for i in sorted(units)
        )

    def chars_of(self, units: set[int]) -> int:
        return sum(self.units[i].chars for i in units)


@dataclass
class Batch:
    criteria: list[Criterion]
    units: dict[
        str, set[int]
    ]  # tài liệu -> section được chọn (hợp các route của tiêu chí trong batch)


def plan_batches(
    criteria: list[Criterion],
    routes: dict[str, dict[str, Route]],
    indexes: dict[str, SectionIndex],
    max_size: int,
    max_chars: int,
) -> list[Batch]:
    """Gom tiêu chí theo thứ tự checklist; đóng batch khi đủ số tiêu chí hoặc hợp các
    section vượt `max_chars`.

    `routes`: tài liệu -> mã tiêu chí -> Route. Tiêu chí cùng nhóm (cùng area) thường
    dùng chung section, nên gom theo thứ tự checklist giữ được phần nội dung chung
    lớn."""
    batches: list[Batch] = []
    cur: Batch | None = None
    for c in criteria:
        mine = {d: set(r[c.id].units) for d, r in routes.items() if c.id in r}
        if cur is not None:
            merged = {
                d: cur.units.get(d, set()) | mine.get(d, set())
                for d in set(cur.units) | set(mine)
            }
            size = sum(indexes[d].chars_of(u) for d, u in merged.items())
            if len(cur.criteria) < max_size and size <= max_chars:
                cur.criteria.append(c)
                cur.units = merged
                continue
        cur = Batch([c], mine)
        batches.append(cur)
    return batches
