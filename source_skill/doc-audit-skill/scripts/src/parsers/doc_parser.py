"""Bóc tách .docx / .pdf / .md thành cây section (heading -> nội dung -> section con),
kèm báo cáo chất lượng parse.

.docx được đọc thẳng từ XML (không qua API đoạn văn của python-docx) để không mất chữ
nằm trong: content control (w:sdt), text box, track changes chưa accept (w:ins),
hyperlink/field, bảng lồng trong ô. Mục lục (TOC) bị bỏ có chủ đích: nó lặp lại mọi tiêu
đề và làm sai việc tìm từ khoá/trích dẫn.

Hình: ảnh (PNG/JPEG/GIF/WebP) được trích kèm chú thích "Hình n: …" và alt text, để lại
chỗ giữ "[Hình n – nội dung hình chưa được đọc]" đúng vị trí; model vision đọc sau
(src/retrieval/figures.py) và thay chỗ giữ bằng mô tả. Chữ trong SmartArt được đọc thẳng
từ XML. EMF/WMF (thường dán từ Visio), biểu đồ: chỉ ghi nhận.

`ParseReport` cho biết parser có đọc đủ không: tỷ lệ chữ trích được so với chữ có trong
file, cấu trúc heading, số hình (sơ đồ không đọc được). Có cảnh báo -> không tin kết
luận "tài liệu không đề cập" (MISSING).
"""

from __future__ import annotations

import re
import unicodedata
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, PrivateAttr

_NUMBERED_HEADING = re.compile(r"^(\d+(?:\.\d+){0,4})\.?\s+(\S.{0,120})$")
_HEADING_STYLE = re.compile(r"(?:heading|tiêu đề)\s*(\d)?", re.IGNORECASE)

# Ngưỡng của ParseReport
MIN_COVERAGE = 0.98  # dưới mức này: parser bỏ sót chữ -> cảnh báo
FLAT_DOC_MIN_CHARS = 5_000  # tài liệu dài hơn mà không có heading nào -> cảnh báo
LARGEST_SECTION_SHARE = (
    0.5  # một section chiếm hơn nửa tài liệu dài -> có thể heading không được nhận diện
)
LARGEST_SECTION_MIN_CHARS = 50_000


def normalize(text: str) -> str:
    """Bỏ dấu tiếng Việt + lowercase để so khớp từ khoá."""
    text = text.replace("đ", "d").replace("Đ", "D")
    text = unicodedata.normalize("NFD", text)
    text = "".join(c for c in text if unicodedata.category(c) != "Mn")
    return re.sub(r"\s+", " ", text).strip().lower()


class Section(BaseModel):
    title: str
    level: int
    path: str = ""
    text: str = ""
    images: int = 0  # số hình (sơ đồ) trong section; nội dung hình không được đọc
    children: list[Section] = Field(default_factory=list)

    def total_chars(self) -> int:
        return len(self.text) + sum(c.total_chars() for c in self.children)


FIGURE_FORMATS = {
    "image/png",
    "image/jpeg",
    "image/gif",
    "image/webp",
}  # định dạng model vision nhận
# chuyển được sang PNG trước khi đọc (src/retrieval/convert.py): EMF/WMF (Visio),
# TIFF, BMP
CONVERTIBLE_FORMATS = {
    "image/x-emf",
    "image/emf",
    "image/x-wmf",
    "image/wmf",
    "image/tiff",
    "image/bmp",
    "image/x-ms-bmp",
}
MIN_FIGURE_BYTES = 2_000  # nhỏ hơn: icon/logo, bỏ qua
MIN_FIGURE_CM = 1.5  # cả hai chiều nhỏ hơn: icon, bỏ qua
_EMU_PER_CM = 360_000
_CAPTION = re.compile(
    r"^\s*(hình|hinh|figure|fig\.|sơ đồ|so do|biểu đồ)\s*\d", re.IGNORECASE
)
FIGURE_BLOCK = re.compile(
    r"\[HÌNH (\d+) – mô tả tự động[^\]]*\](.*?)\[/HÌNH \1\]", re.DOTALL
)


class Figure(BaseModel):
    """Một hình trong tài liệu. Nội dung hình (bytes) giữ ngoài model, trong
    DocTree.figure_blob(sha)."""

    number: int
    section: str  # đường dẫn section chứa hình (lúc parse)
    content_type: str = ""
    source_type: str = ""  # định dạng gốc nếu đã chuyển sang PNG (VD image/x-emf)
    converted_by: str = (
        ""  # công cụ đã chuyển (LibreOffice, Inkscape, trích bitmap nhúng)
    )
    sha: str = ""  # hash nội dung ảnh GỐC: khoá cache mô tả và cache ảnh đã chuyển
    size: int = 0
    width_cm: float | None = None
    height_cm: float | None = None
    alt: str = ""  # alt text / tiêu đề hình do tác giả đặt
    caption: str = ""  # chú thích liền trước/sau ("Hình 3: ...")
    placeholder: str = (
        ""  # chuỗi giữ chỗ trong text section, được thay bằng mô tả khi đọc hình
    )
    status: Literal["pending", "described", "skipped"] = "pending"
    skip_reason: str = ""
    kind: str = ""  # loại hình do model vision nhận diện (c4_container, sequence, ...)


class ParseReport(BaseModel):
    """Chất lượng parse của một tài liệu. `warnings` là vấn đề làm mất/sai nội dung;
    `notes` chỉ để biết."""

    format: str
    source_chars: int | None = (
        # ký tự văn bản trong file gốc (docx: mọi w:t của body); None = không đo được
        None
    )
    extracted_chars: int = 0  # ký tự đã đọc được vào cây section
    skipped_chars: int = 0  # ký tự bỏ có chủ đích (mục lục)
    coverage: float | None = None  # (extracted + skipped) / source
    headings: int = 0
    max_depth: int = 0
    largest_section: str = ""
    largest_section_share: float = 0.0
    images: int = 0
    smartart: int = 0  # SmartArt: chữ được đọc thẳng từ XML
    other_graphics: int = 0  # biểu đồ (chart) và đồ hoạ khác không đọc được
    pages_without_text: list[int] = Field(
        default_factory=list
    )  # PDF: trang không có chữ (thường là bản scan)
    warnings: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class DocTree(BaseModel):
    source: str
    title: str = ""
    root: Section = Field(default_factory=lambda: Section(title="(root)", level=0))
    parse_report: ParseReport | None = None
    figures: list[Figure] = Field(default_factory=list)
    _blobs: dict[str, bytes] = PrivateAttr(default_factory=dict)

    def figure_blob(self, sha: str) -> bytes | None:
        return self._blobs.get(sha)

    def replace_text(self, old: str, new: str) -> bool:
        """Thay chuỗi (chỗ giữ của hình) trong text của section chứa nó. -> True nếu tìm
        thấy."""
        for s in [self.root, *self.iter_sections()]:
            if old in s.text:
                s.text = s.text.replace(old, new)
                return True
        return False

    def iter_sections(self):
        stack = list(reversed(self.root.children))
        while stack:
            s = stack.pop()
            yield s
            stack.extend(reversed(s.children))

    def find(self, keywords: list[str]) -> list[Section]:
        kws = [normalize(k) for k in keywords]
        return [
            s for s in self.iter_sections() if any(k in normalize(s.title) for k in kws)
        ]

    def render(self, max_chars: int | None = None) -> tuple[str, list[str]]:
        """-> (markdown, path các section bị lược vì vượt max_chars).

        Cắt theo ranh giới section, không cắt giữa chừng (trừ section đầu tiên vượt ngân
        sách), và cuối nội dung liệt kê các section bị lược để LLM biết chúng tồn tại mà
        không kết luận "không đề cập".
        """
        parts: list[tuple[str, str]] = []
        if self.root.text:
            parts.append(("(đầu tài liệu)", self.root.text))
        parts += [
            (s.path, f"{'#' * min(s.level, 6)} {s.title}\n{s.text}".rstrip())
            for s in self.iter_sections()
        ]

        out: list[str] = []
        omitted: list[str] = []
        used = 0
        for path, part in parts:
            if omitted or (max_chars and used + len(part) > max_chars):
                remaining = (max_chars or 0) - used
                if (
                    not omitted and remaining > 2_000
                ):  # còn nhiều chỗ: lấy phần đầu section này
                    out.append(
                        part[:remaining] + "\n…[phần còn lại của section bị lược]"
                    )
                    omitted.append(f"{path} (phần còn lại)")
                else:
                    omitted.append(path)
                continue
            out.append(part)
            used += len(part) + 2
        md = "\n\n".join(out)
        if omitted:
            listed = omitted[:300]
            more = (
                f"\n- … và {len(omitted) - len(listed)} section khác"
                if len(omitted) > len(listed)
                else ""
            )
            md += (
                (
                    "\n\n## [ĐÃ LƯỢC BỚT] Các section sau vượt giới hạn độ dài và "
                    "KHÔNG có trong nội dung trên\n"
                )
                + "\n".join(f"- {p}" for p in listed)
                + more
            )
        return md, omitted

    def to_markdown(self, max_chars: int | None = None) -> str:
        return self.render(max_chars)[0]


class _TreeBuilder:
    def __init__(self, source: str):
        self.tree = DocTree(source=source)
        self.stack: list[Section] = [self.tree.root]

    def heading(self, title: str, level: int) -> None:
        while self.stack[-1].level >= level:
            self.stack.pop()
        parent = self.stack[-1]
        title = title.strip()
        path = f"{parent.path} > {title}" if parent.path else title
        sec = Section(title=title, level=level, path=path)
        parent.children.append(sec)
        self.stack.append(sec)

    def text(self, content: str) -> None:
        content = content.strip()
        if content:
            cur = self.stack[-1]
            cur.text = f"{cur.text}\n{content}" if cur.text else content

    def image(self, n: int = 1) -> None:
        self.stack[-1].images += n


def parse_document(path: str | Path) -> DocTree:
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix == ".docx":
        tree = _DocxParser(path).parse()
    elif suffix == ".pdf":
        tree = _parse_pdf(path)
    elif suffix in {".md", ".markdown", ".txt"}:
        tree = _parse_markdown(path)
    else:
        raise ValueError(f"Định dạng không hỗ trợ: {suffix}")
    _finish_report(tree)
    return tree


# ---------------------------------------------------------------- docx

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
W_P, W_TBL, W_TR, W_TC, W_T = _W + "p", _W + "tbl", _W + "tr", _W + "tc", _W + "t"
W_SDT, W_SDT_CONTENT, W_SDT_PR, W_CUSTOM_XML = (
    _W + "sdt",
    _W + "sdtContent",
    _W + "sdtPr",
    _W + "customXml",
)
W_TAB, W_BR, W_CR = _W + "tab", _W + "br", _W + "cr"
W_DEL, W_MOVE_FROM = _W + "del", _W + "moveFrom"
W_TXBX, W_DRAWING, W_PICT = _W + "txbxContent", _W + "drawing", _W + "pict"
W_PPR, W_PSTYLE, W_OUTLINE, W_VAL = (
    _W + "pPr",
    _W + "pStyle",
    _W + "outlineLvl",
    _W + "val",
)
MC_ALT, MC_CHOICE, MC_FALLBACK = (
    _MC + "AlternateContent",
    _MC + "Choice",
    _MC + "Fallback",
)
W_OBJECT = _W + "object"
_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_WP = "{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}"
A_BLIP, A_T = _A + "blip", _A + "t"
WP_DOCPR, WP_EXTENT = _WP + "docPr", _WP + "extent"
V_IMAGEDATA = "{urn:schemas-microsoft-com:vml}imagedata"
DGM_RELIDS = "{http://schemas.openxmlformats.org/drawingml/2006/diagram}relIds"
_WRAPPERS = (W_SDT_CONTENT, W_CUSTOM_XML)  # phần tử chỉ bọc nội dung, đi xuyên qua


def _inner(el):
    """Nội dung bên trong một phần tử bọc (sdt -> sdtContent; customXml -> chính nó);
    None nếu rỗng."""
    return el.find(W_SDT_CONTENT) if el.tag == W_SDT else el


def _wt_chars(el) -> int:
    """Số ký tự w:t trong el, không tính bản sao trong mc:Fallback (Word lưu text box 2
    lần: Choice + Fallback)."""
    total = sum(len(t.text or "") for t in el.iter(W_T))
    dup = sum(len(t.text or "") for fb in el.iter(MC_FALLBACK) for t in fb.iter(W_T))
    return total - dup


def _is_toc_sdt(sdt) -> bool:
    pr = sdt.find(W_SDT_PR)
    if pr is None:
        return False
    return any(
        "table of contents" in (g.get(W_VAL) or "").lower()
        for g in pr.iter(_W + "docPartGallery")
    )


class _DocxParser:
    def __init__(self, path: Path):
        from docx import Document

        self.path = path
        self.doc = Document(str(path))
        self.b = _TreeBuilder(str(path))
        self.b.tree.title = self.doc.core_properties.title or path.stem
        self.styles, self.default_style = self._load_styles()
        self.extracted = 0
        self.skipped = 0
        self.images = 0
        self.smartart = 0
        self.other_graphics = 0
        self.prev_caption = ""  # đoạn trước là chú thích hình (chú thích đặt trên hình)
        self.uncaptioned: list[Figure] = (
            []
        )  # hình ở đoạn trước chưa có chú thích (chú thích đặt dưới hình)

    def parse(self) -> DocTree:
        body = self.doc.element.body
        self._blocks(body, in_box=False)
        tree = self.b.tree
        source = _wt_chars(body)
        tree.parse_report = ParseReport(
            format="docx",
            source_chars=source,
            extracted_chars=self.extracted,
            skipped_chars=self.skipped,
            coverage=(
                round(min(1.0, (self.extracted + self.skipped) / source), 4)
                if source
                else None
            ),
            images=self.images,
            smartart=self.smartart,
            other_graphics=self.other_graphics,
        )
        return tree

    # -- styles: styleId -> (name, basedOn, outlineLvl); style thiếu w:styleId có khoá
    # None
    def _load_styles(
        self,
    ) -> tuple[dict[str | None, tuple[str, str | None, int | None]], str | None]:
        styles, default = {}, None
        for st in self.doc.styles.element.iterchildren(_W + "style"):
            if st.get(_W + "type") != "paragraph":
                continue
            sid = st.get(_W + "styleId")
            name_el, based_el = st.find(_W + "name"), st.find(_W + "basedOn")
            outline = st.find(f"{W_PPR}/{W_OUTLINE}")
            styles[sid] = (
                name_el.get(W_VAL) if name_el is not None else sid,
                based_el.get(W_VAL) if based_el is not None else None,
                int(outline.get(W_VAL)) if outline is not None else None,
            )
            if st.get(_W + "default") in ("1", "true"):
                default = sid
        return styles, default

    def _style_id(self, p) -> str | None:
        ps = p.find(f"{W_PPR}/{W_PSTYLE}")
        return ps.get(W_VAL) if ps is not None else self.default_style

    def _style_name(self, sid: str | None) -> str:
        return self.styles.get(sid, (sid or "", None, None))[0] or ""

    def _heading_level(self, p, sid: str | None) -> int | None:
        """Cấp heading: outlineLvl của đoạn > tên/outlineLvl của style (theo chuỗi
        basedOn). outlineLvl 9 = thân bài."""
        own = p.find(f"{W_PPR}/{W_OUTLINE}")
        if own is not None:
            lvl = int(own.get(W_VAL))
            return lvl + 1 if lvl < 9 else None
        seen = set()
        while sid and sid not in seen and sid in self.styles:
            seen.add(sid)
            name, based, outline = self.styles[sid]
            if m := _HEADING_STYLE.match(name.strip()):
                return int(m.group(1)) if m.group(1) else 1
            if outline is not None:
                return outline + 1 if outline < 9 else None
            sid = based
        return None

    # -- block-level: body, ô bảng, text box, sdtContent
    def _blocks(self, parent, in_box: bool) -> None:
        for el in parent:
            tag = el.tag
            if tag == W_P:
                self._paragraph(el, in_box)
            elif tag == W_TBL:
                self.b.text(table_to_markdown(self._table_rows(el)))
            elif tag == W_SDT:
                if _is_toc_sdt(el):
                    self.skipped += _wt_chars(el)
                elif (content := el.find(W_SDT_CONTENT)) is not None:
                    self._blocks(content, in_box)
            elif tag in _WRAPPERS:
                self._blocks(el, in_box)
            elif tag == MC_ALT and (choice := el.find(MC_CHOICE)) is not None:
                self._blocks(choice, in_box)

    def _paragraph(self, p, in_box: bool) -> None:
        sid = self._style_id(p)
        name = self._style_name(sid).strip().lower()
        if name.startswith("toc"):  # dòng mục lục / tiêu đề mục lục
            self.skipped += _wt_chars(p)
            return
        text, boxes, figs = self._read(p)
        holders = " ".join(f.placeholder for f in figs)
        self._captions(text, name, figs)
        if name == "title" and not in_box:
            self.b.tree.title = text.strip() or self.b.tree.title
            self.b.text(holders)
        else:
            level = None if in_box else self._heading_level(p, sid)
            if level and text.strip():
                self.b.heading(text, level)
                self.b.text(holders)
            else:
                self.b.text(f"{text} {holders}" if holders else text)
        for box in boxes:  # chữ trong text box: thêm sau đoạn neo, không coi là heading
            self._blocks(box, in_box=True)

    def _captions(self, text: str, style: str, figs: list[Figure]) -> None:
        """Ghép chú thích "Hình n: ..." với hình liền trước (chú thích dưới) hoặc liền
        sau (chú thích trên)."""
        is_caption = bool(text.strip()) and (
            "caption" in style or bool(_CAPTION.match(text))
        )
        if figs:
            for f in figs:
                if is_caption:
                    f.caption = text.strip()
                elif self.prev_caption:
                    f.caption = self.prev_caption
            self.uncaptioned = [f for f in figs if not f.caption]
            self.prev_caption = ""
            return
        if is_caption and self.uncaptioned:
            for f in self.uncaptioned:
                f.caption = text.strip()
            self.uncaptioned = []
            self.prev_caption = ""
            return
        self.uncaptioned = []
        self.prev_caption = text.strip() if is_caption else ""

    def _read(self, p) -> tuple[str, list, list[Figure]]:
        """Đọc một đoạn và cộng dồn thống kê -> (text, các text box trong đoạn, các hình
        trong đoạn)."""
        text, chars, boxes, images = self._inline(p)
        self.extracted += chars
        figs = [self._figure(info) for info in images]
        if figs:
            self.images += len(figs)
            self.b.image(len(figs))
        return text, boxes, figs

    def _figure(self, info: dict) -> Figure:
        tree = self.b.tree
        n = len(tree.figures) + 1
        cur = self.b.stack[-1]
        fig = Figure(
            number=n,
            section=cur.path or "(đầu tài liệu)",
            alt=info.get("alt", ""),
            placeholder=f"[Hình {n} – nội dung hình chưa được đọc]",
            width_cm=round(info["cx"] / _EMU_PER_CM, 1) if info.get("cx") else None,
            height_cm=round(info["cy"] / _EMU_PER_CM, 1) if info.get("cy") else None,
        )
        part = self.doc.part.related_parts.get(info["rid"]) if info.get("rid") else None
        blob = getattr(part, "blob", None)
        if blob is None:
            fig.status, fig.skip_reason = (
                "skipped",
                "liên kết ngoài / không tìm thấy ảnh trong file",
            )
        else:
            import hashlib

            fig.content_type, fig.size = getattr(part, "content_type", ""), len(blob)
            fig.sha = hashlib.sha256(blob).hexdigest()[:32]
            tree._blobs[fig.sha] = blob
            small = (fig.width_cm or 99) < MIN_FIGURE_CM and (
                fig.height_cm or 99
            ) < MIN_FIGURE_CM
            vector = (
                fig.content_type in CONVERTIBLE_FORMATS and "mf" in fig.content_type
            )  # EMF/WMF: nhỏ vẫn là sơ đồ
            if fig.content_type not in FIGURE_FORMATS | CONVERTIBLE_FORMATS:
                fig.status, fig.skip_reason = (
                    "skipped",
                    f"định dạng {fig.content_type or '?'} chưa hỗ trợ",
                )
            elif small or (fig.size < MIN_FIGURE_BYTES and not vector):
                fig.status, fig.skip_reason = "skipped", "quá nhỏ (icon/logo)"
        tree.figures.append(fig)
        return fig

    def _smartart_text(self, rid: str | None) -> str:
        part = self.doc.part.related_parts.get(rid) if rid else None
        if part is None:
            return ""
        from lxml import etree

        try:
            root = etree.fromstring(part.blob)
        except (etree.XMLSyntaxError, ValueError):
            return ""
        return "; ".join(
            t.text.strip() for t in root.iter(A_T) if t.text and t.text.strip()
        )

    def _graphic(self, el, images: list[dict], parts: list[str]) -> bool:
        """w:drawing / w:pict / w:object không phải text box: ảnh, SmartArt hoặc đồ hoạ
        khác. -> True nếu đã xử lý."""
        if next(el.iter(W_TXBX), None) is not None:
            return False
        blip = next((b for b in el.iter(A_BLIP) if b.get(_R + "embed")), None)
        vml = next((v for v in el.iter(V_IMAGEDATA) if v.get(_R + "id")), None)
        doc_pr, extent = next(el.iter(WP_DOCPR), None), next(el.iter(WP_EXTENT), None)
        alt = (
            " – ".join(
                x
                for x in (
                    (doc_pr.get("title") or "").strip(),
                    (doc_pr.get("descr") or "").strip(),
                )
                if x
            )
            if doc_pr is not None
            else ""
        )
        holder, rid_attr = (blip, "embed") if blip is not None else (vml, "id")
        if holder is not None:
            images.append(
                {
                    "rid": holder.get(_R + rid_attr),
                    "alt": alt,
                    "cx": int(extent.get("cx", 0)) if extent is not None else 0,
                    "cy": int(extent.get("cy", 0)) if extent is not None else 0,
                }
            )
        elif (dgm := next(el.iter(DGM_RELIDS), None)) is not None:
            self.smartart += 1
            if text := self._smartart_text(dgm.get(_R + "dm")):
                parts.append(f" [SmartArt: {text}] ")
        else:
            self.other_graphics += 1
        return True

    def _inline(self, p) -> tuple[str, int, list, list[dict]]:
        """Chữ của một đoạn theo thứ tự -> (text, số ký tự w:t, các txbxContent, thông
        tin các ảnh)."""
        parts: list[str] = []
        boxes: list = []
        images: list[dict] = []
        counts = {"chars": 0}

        def walk(el):
            for ch in el:
                tag = ch.tag
                if tag == W_T:
                    parts.append(ch.text or "")
                    counts["chars"] += len(ch.text or "")
                elif tag == W_TAB:
                    parts.append(" ")
                elif tag in (W_BR, W_CR):
                    parts.append("\n")
                elif tag in (W_DEL, W_MOVE_FROM, MC_FALLBACK, W_PPR):
                    # chữ đã xoá (track changes), bản sao fallback, thuộc tính đoạn
                    continue
                elif tag == W_TXBX:
                    boxes.append(ch)
                elif tag in (W_DRAWING, W_PICT, W_OBJECT):
                    if not self._graphic(ch, images, parts):
                        walk(ch)  # text box: lấy txbxContent
                else:
                    walk(ch)

        walk(p)
        return "".join(parts), counts["chars"], boxes, images

    def _rows(self, tbl):
        for el in tbl:
            if el.tag == W_TR:
                yield el
            elif el.tag in (W_SDT, *_WRAPPERS) and (inner := _inner(el)) is not None:
                yield from self._rows(inner)

    def _cells(self, tr):
        for el in tr:
            if el.tag == W_TC:
                yield el
            elif el.tag in (W_SDT, *_WRAPPERS) and (inner := _inner(el)) is not None:
                yield from self._cells(inner)

    def _table_rows(self, tbl) -> list[list[str]]:
        # đọc từng w:tc (không qua row.cells của python-docx, vốn lặp lại ô gộp)
        return [
            [self._cell_text(tc) for tc in self._cells(tr)] for tr in self._rows(tbl)
        ]

    def _cell_text(self, container) -> str:
        out: list[str] = []
        for el in container:
            tag = el.tag
            if tag == W_P:
                text, boxes, figs = self._read(el)
                out.append(
                    " ".join([text.strip(), *(f.placeholder for f in figs)]).strip()
                )
                out += [self._cell_text(box) for box in boxes]
            elif tag == W_TBL:  # bảng lồng: làm phẳng "a / b; c / d"
                out.append(
                    "; ".join(
                        " / ".join(c for c in row if c) for row in self._table_rows(el)
                    )
                )
            elif tag in (W_SDT, *_WRAPPERS) and (inner := _inner(el)) is not None:
                out.append(self._cell_text(inner))
        return " ".join(s for s in out if s)


# ---------------------------------------------------------------- md, pdf


def _parse_markdown(path: Path) -> DocTree:
    b = _TreeBuilder(str(path))
    b.tree.title = path.stem
    in_code = False
    chars = 0
    for line in path.read_text(encoding="utf-8").splitlines():
        chars += len(line)
        if line.strip().startswith("```"):
            in_code = not in_code
        m = None if in_code else re.match(r"^(#{1,6})\s+(.*)$", line)
        if m:
            b.heading(m.group(2), len(m.group(1)))
        else:
            b.text(line)
    b.tree.parse_report = ParseReport(format="md", extracted_chars=chars)
    return b.tree


def _parse_pdf(path: Path) -> DocTree:
    """PDF không có style heading -> heuristic: dòng dạng '3.2 Tiêu đề' là heading."""
    from pypdf import PdfReader

    b = _TreeBuilder(str(path))
    b.tree.title = path.stem
    chars, empty = 0, []
    for no, page in enumerate(PdfReader(str(path)).pages, start=1):
        text = page.extract_text() or ""
        if not text.strip():
            empty.append(no)
        chars += len(text)
        for line in text.splitlines():
            m = _NUMBERED_HEADING.match(line.strip())
            if m and len(line) < 120 and not line.strip().endswith("."):
                b.heading(line.strip(), m.group(1).count(".") + 1)
            else:
                b.text(line)
    b.tree.parse_report = ParseReport(
        format="pdf", extracted_chars=chars, pages_without_text=empty
    )
    return b.tree


# ---------------------------------------------------------------- báo cáo chất lượng


def _finish_report(tree: DocTree) -> None:
    """Điền thống kê cấu trúc và cảnh báo vào tree.parse_report (dùng chung cho mọi định
    dạng)."""
    r = tree.parse_report or ParseReport(format="?")
    sections = list(tree.iter_sections())
    r.headings = len(sections)
    r.max_depth = max((s.path.count(" > ") + 1 for s in sections), default=0)
    total = len(tree.root.text) + sum(len(s.text) for s in sections)
    if r.format != "docx":
        r.images = sum(s.images for s in sections) + tree.root.images
    # section "lá" lớn nhất theo nội dung riêng (không gồm con)
    candidates = [("(đầu tài liệu)", len(tree.root.text))] + [
        (s.path, len(s.text)) for s in sections
    ]
    path, size = max(candidates, key=lambda x: x[1])
    r.largest_section, r.largest_section_share = path, (
        round(size / total, 3) if total else 0.0
    )
    _add_warnings(r, sections, total)
    tree.parse_report = r


def _add_warnings(r: ParseReport, sections: list[Section], total: int) -> None:
    if r.coverage is not None and r.coverage < MIN_COVERAGE:
        lost = (r.source_chars or 0) - r.extracted_chars - r.skipped_chars
        r.warnings.append(
            f"Parser chỉ đọc được {r.coverage:.1%} chữ trong file (thiếu "
            f"~{lost:,} ký tự)."
        )
    if r.pages_without_text:
        pages = ", ".join(map(str, r.pages_without_text[:20])) + (
            "…" if len(r.pages_without_text) > 20 else ""
        )
        r.warnings.append(
            f"{len(r.pages_without_text)} trang PDF không có chữ (có thể là bản "
            f"scan): trang {pages}."
        )
    if not sections and total > FLAT_DOC_MIN_CHARS:
        r.warnings.append(
            "Không nhận diện được heading nào: vị trí bằng chứng và kiểm tra "
            "section bắt buộc "
            "không dùng được (style heading tuỳ biến hoặc PDF không đánh số mục)."
        )
    elif (
        total > LARGEST_SECTION_MIN_CHARS
        and r.largest_section_share > LARGEST_SECTION_SHARE
    ):
        r.warnings.append(
            f"Section '{r.largest_section}' chiếm {r.largest_section_share:.0%} "
            "nội dung: có thể nhiều heading "
            "không được nhận diện."
        )
    if r.images:
        top = sorted(((s.images, s.path) for s in sections if s.images), reverse=True)[
            :5
        ]
        where = "; ".join(f"{p} ({n})" for n, p in top)
        r.notes.append(
            f"{r.images} hình" + (f", nhiều nhất ở: {where}." if where else ".")
        )
    if r.smartart:
        r.notes.append(f"{r.smartart} SmartArt: đã lấy chữ trong hình.")
    if r.other_graphics:
        r.notes.append(
            f"{r.other_graphics} biểu đồ/đồ hoạ khác (chart, shape) không đọc "
            "được nội dung."
        )
    if r.skipped_chars:
        r.notes.append(f"Bỏ qua mục lục ({r.skipped_chars:,} ký tự).")


def table_to_markdown(rows: list[list[str]]) -> str:
    rows = [r for r in rows if any(c for c in r)]
    if not rows:
        return ""
    width = max(len(r) for r in rows)
    rows = [
        [c.replace("\n", " ").replace("|", "/") for c in r] + [""] * (width - len(r))
        for r in rows
    ]
    lines = ["| " + " | ".join(rows[0]) + " |", "|" + "---|" * width]
    lines += ["| " + " | ".join(r) + " |" for r in rows[1:]]
    return "\n".join(lines)
