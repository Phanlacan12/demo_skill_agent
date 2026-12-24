"""Đọc hình (sơ đồ C4, deployment, tuần tự, ERD...) bằng model vision -> mô tả có cấu
trúc chèn vào text section.

Mô tả thay vào chỗ giữ "[Hình n – nội dung hình chưa được đọc]" mà parser đặt đúng vị
trí hình, nên các bước sau (định tuyến, đọc lướt, thẩm định, kiểm chứng trích dẫn) dùng
nội dung sơ đồ như chữ thường. Khối mô tả có dấu "[HÌNH n – mô tả tự động …] … [/HÌNH
n]": DocIndex coi mỗi khối là một đoạn riêng với vị trí "<section> › Hình n (mô tả tự
động)", nên bằng chứng lấy từ hình luôn lộ rõ là do máy đọc.

Cache theo hash ảnh + model + prompt: hình không đổi thì không đọc lại, kể cả khi chuyển
sang tài liệu khác.
"""

from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
from typing import Literal

from langchain_core.messages import HumanMessage
from pydantic import BaseModel, Field
from src.config import get_settings
from src.parsers.doc_parser import DocTree, Figure
from src.retrieval.cache import JsonCache, content_key
from src.retrieval.convert import CONVERTIBLE, Converter, convert_to_png, find_converter
from src.retrieval.notes import Invoke

FigureKind = Literal[
    "c4_context",
    "c4_container",
    "c4_component",
    "deployment",
    "sequence",
    "flow",
    "erd",
    "other_diagram",
    "screenshot",
    "table_image",
    "photo",
    "other",
]
KIND_LABEL = {
    "c4_context": "Sơ đồ ngữ cảnh hệ thống (C4 mức 1)",
    "c4_container": "Sơ đồ container (C4 mức 2)",
    "c4_component": "Sơ đồ component (C4 mức 3)",
    "deployment": "Sơ đồ triển khai",
    "sequence": "Sơ đồ tuần tự",
    "flow": "Lưu đồ / luồng xử lý",
    "erd": "Sơ đồ dữ liệu (ERD)",
    "other_diagram": "Sơ đồ",
    "screenshot": "Ảnh chụp màn hình",
    "table_image": "Bảng dạng ảnh",
    "photo": "Ảnh",
    "other": "Hình",
}


class Element(BaseModel):
    name: str
    type: str = Field(
        default="",
        description="person | software_system | external_system | container | "
        "component | database | queue | node | other",
    )
    technology: str = ""
    description: str = ""


class Relation(BaseModel):
    source: str
    target: str
    label: str = ""
    technology: str = Field(
        default="",
        description="Giao thức/công nghệ ghi trên mũi tên, VD 'HTTPS/JSON', 'Kafka'",
    )


class FigureDescription(BaseModel):
    kind: FigureKind
    title: str = Field(default="", description="Tiêu đề ghi trên hình, nếu có")
    summary: str = Field(description="Hình thể hiện gì, 1-2 câu")
    elements: list[Element] = Field(default_factory=list)
    relations: list[Relation] = Field(default_factory=list)
    other_text: list[str] = Field(
        default_factory=list, description="Chữ khác trên hình, chép nguyên văn"
    )
    unreadable: bool = Field(
        default=False, description="True nếu hình quá mờ/nhỏ, không đọc được chữ"
    )


def render(fig: Figure, d: FigureDescription) -> str:
    head = (
        f"[HÌNH {fig.number} – mô tả tự động từ hình, cần đối chiếu hình gốc] "
        f"{KIND_LABEL.get(d.kind, 'Hình')}"
    )
    if d.title:
        head += f": {d.title}"
    lines = [head]
    if fig.caption:
        lines.append(f"Chú thích: {fig.caption}")
    if d.unreadable:
        lines.append("Hình mờ hoặc quá nhỏ, không đọc được chữ.")
    lines.append(f"Tóm tắt: {d.summary}")
    if d.elements:
        lines.append("Thành phần:")
        for e in d.elements:
            meta = "; ".join(x for x in (e.type, e.technology) if x)
            lines.append(
                f"- {e.name}"
                + (f" [{meta}]" if meta else "")
                + (f": {e.description}" if e.description else "")
            )
    if d.relations:
        lines.append("Quan hệ:")
        for r in d.relations:
            lines.append(
                f"- {r.source} → {r.target}"
                + (f": {r.label}" if r.label else "")
                + (f" [{r.technology}]" if r.technology else "")
            )
    if d.other_text:
        lines.append("Chữ khác trên hình: " + " | ".join(d.other_text))
    lines.append(f"[/HÌNH {fig.number}]")
    return "\n".join(lines)


def describe_figures(
    kind: str,
    tree: DocTree,
    invoke: Invoke,
    *,
    system: str,
    model: str,
    prompt_hash: str,
    max_bytes: int,
    max_count: int,
    converter: Converter | None = None,
) -> tuple[DocTree, list[dict], dict]:
    """-> (bản sao tree đã chèn mô tả, bản ghi call, thống kê). Không sửa tree gốc.

    `converter`: công cụ chuyển EMF/WMF/TIFF/BMP sang PNG; None = tự dò theo cấu hình.
    """
    out = tree.model_copy(deep=True)
    out._blobs = dict(
        tree._blobs
    )  # ảnh đã chuyển sang PNG thay ảnh gốc trong bản sao, không sửa tree gốc
    cache = JsonCache("figures")
    stats = {"described": 0, "cached": 0, "skipped": 0, "failed": 0, "converted": 0}
    todo: list[tuple[Figure, str]] = []
    for fig in out.figures:
        if fig.status == "pending" and len(todo) >= max_count:
            fig.status, fig.skip_reason = (
                "skipped",
                f"vượt giới hạn {max_count} hình mỗi tài liệu",
            )
        if fig.status != "pending":
            stats["skipped"] += 1
            continue
        key = content_key("figure", model, prompt_hash, fig.sha, fig.caption, fig.alt)
        if (
            hit := cache.get(key)
        ) is not None:  # đã đọc: không cần chuyển định dạng lại
            _apply(out, fig, FigureDescription.model_validate(hit))
            stats["cached"] += 1
        else:
            todo.append((fig, key))

    todo = _convert(out, todo, converter, stats)
    for fig, _ in list(todo):
        if fig.size > max_bytes:
            fig.status, fig.skip_reason = (
                "skipped",
                f"ảnh lớn hơn {max_bytes // 1_000_000} MB",
            )
            stats["skipped"] += 1
    todo = [(f, k) for f, k in todo if f.status == "pending"]

    def run(job):
        fig, key = job
        blob = out.figure_blob(fig.sha) or b""
        ctx = [f"Tài liệu: {kind.upper()}", f"Section: {fig.section}"]
        ctx += [f"Chú thích: {fig.caption}"] * bool(fig.caption) + [
            f"Alt text: {fig.alt}"
        ] * bool(fig.alt)
        msg = HumanMessage(
            content=[
                {
                    "type": "image_url",
                    "image_url": {
                        "url": f"data:{fig.content_type};base64,"
                        f"{base64.b64encode(blob).decode()}"
                    },
                },
                {
                    "type": "text",
                    "text": "\n".join(ctx) + "\n\nMô tả hình theo yêu cầu.",
                },
            ]
        )
        result, rec = invoke(
            f"figure#{kind}-{fig.number}", system, msg, FigureDescription
        )
        return fig, key, result, rec

    calls: list[dict] = []
    if todo:
        with ThreadPoolExecutor(max_workers=min(4, len(todo))) as pool:
            for fig, key, result, rec in pool.map(run, todo):
                calls.append(rec)
                if result is None:
                    stats["failed"] += 1
                    continue
                cache.put(key, result.model_dump(mode="json"))
                _apply(out, fig, result)
                stats["described"] += 1
    return out, calls, stats


def _convert(
    out: DocTree,
    todo: list[tuple[Figure, str]],
    converter: Converter | None,
    stats: dict,
) -> list[tuple[Figure, str]]:
    """Chuyển ảnh EMF/WMF/TIFF/BMP cần đọc sang PNG (cache theo hash ảnh gốc). Không
    chuyển được -> skipped."""
    need = [f for f, _ in todo if f.content_type in CONVERTIBLE]
    if not need:
        return todo
    s = get_settings()
    if s.image_converter == "none":
        for f in need:
            f.status, f.skip_reason = (
                "skipped",
                f"định dạng {f.content_type} (tắt chuyển đổi ảnh)",
            )
            stats["skipped"] += 1
        return [(f, k) for f, k in todo if f.status == "pending"]
    conv = converter or find_converter(
        s.image_converter, s.soffice_path, s.inkscape_path
    )
    store = s.cache_dir / "converted"
    for f in need:
        cached = store / f"{f.sha}.png"
        png, reason, by = (
            (cached.read_bytes(), "", "cache")
            if cached.exists()
            else (None, "", conv.label)
        )
        if png is None:
            png, reason = convert_to_png(
                out.figure_blob(f.sha) or b"",
                f.content_type,
                conv,
                width_px=s.convert_width_px,
                timeout_s=s.convert_timeout_s,
            )
            if png and conv.kind != "libreoffice" and conv.kind != "inkscape":
                by = "trích bitmap nhúng (Python)"
            if png:
                store.mkdir(parents=True, exist_ok=True)
                cached.write_bytes(png)
        if png is None:
            f.status, f.skip_reason = "skipped", reason
            stats["skipped"] += 1
            continue
        out._blobs[f.sha] = png
        f.source_type, f.content_type, f.size, f.converted_by = (
            f.content_type,
            "image/png",
            len(png),
            by,
        )
        stats["converted"] += 1
    return [(f, k) for f, k in todo if f.status == "pending"]


def _apply(tree: DocTree, fig: Figure, d: FigureDescription) -> None:
    if tree.replace_text(fig.placeholder, render(fig, d)):
        fig.status, fig.kind = "described", d.kind
