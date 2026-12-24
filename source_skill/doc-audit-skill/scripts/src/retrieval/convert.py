"""Chuyển ảnh mà model vision không nhận (EMF/WMF – thường dán từ Visio, TIFF, BMP) sang
PNG.

Thứ tự thử:
1. LibreOffice (`soffice --headless --convert-to png`) – đọc được EMF/WMF vector. Ảnh
   vector được xuất với chiều rộng `width_px` (giữ tỷ lệ theo khung trong header
   EMF/WMF) để chữ nhỏ trên sơ đồ còn đọc được.
2. Inkscape (`inkscape --export-type=png`).
3. Không có công cụ nào: trích ảnh bitmap nhúng trong EMF (EMR_STRETCHDIBITS) bằng
   Python thuần. Chỉ được với EMF bọc một ảnh chụp; sơ đồ vẽ vector (Visio) cần
   LibreOffice/Inkscape.

PNG đã chuyển được cache theo hash ảnh gốc (cache_dir/converted/), không chuyển lại.
"""

from __future__ import annotations

import logging
import os
import shutil
import struct
import subprocess
import tempfile
import zlib
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

VECTOR_TYPES = {
    "image/x-emf": ".emf",
    "image/emf": ".emf",
    "image/x-wmf": ".wmf",
    "image/wmf": ".wmf",
}
RASTER_TYPES = {"image/tiff": ".tiff", "image/bmp": ".bmp", "image/x-ms-bmp": ".bmp"}
CONVERTIBLE = {**VECTOR_TYPES, **RASTER_TYPES}
_MAC_SOFFICE = "/Applications/LibreOffice.app/Contents/MacOS/soffice"
_MAC_INKSCAPE = "/Applications/Inkscape.app/Contents/MacOS/inkscape"


@dataclass
class Converter:
    kind: str  # libreoffice | inkscape | builtin
    path: str = ""

    @property
    def label(self) -> str:
        return {"libreoffice": "LibreOffice", "inkscape": "Inkscape"}.get(
            self.kind, "trích bitmap nhúng (Python)"
        )


def find_converter(
    preference: str = "auto", soffice: str | None = None, inkscape: str | None = None
) -> Converter:
    def which(*names: str) -> str | None:
        for n in names:
            if n and (shutil.which(n) or (os.path.isfile(n) and os.access(n, os.X_OK))):
                return shutil.which(n) or n
        return None

    if preference in ("auto", "libreoffice") and (
        p := which(soffice or "", "soffice", "libreoffice", _MAC_SOFFICE)
    ):
        return Converter("libreoffice", p)
    if preference in ("auto", "inkscape") and (
        p := which(inkscape or "", "inkscape", _MAC_INKSCAPE)
    ):
        return Converter("inkscape", p)
    return Converter("builtin")


def convert_to_png(
    blob: bytes,
    content_type: str,
    conv: Converter,
    *,
    width_px: int = 1600,
    timeout_s: int = 120,
) -> tuple[bytes | None, str]:
    """-> (PNG | None, lý do nếu không chuyển được)."""
    ext = CONVERTIBLE.get(content_type)
    if not ext:
        return None, f"định dạng {content_type} không chuyển được"
    size = target_size(blob, ext, width_px) if ext in (".emf", ".wmf") else None
    if conv.kind in ("libreoffice", "inkscape"):
        try:
            png = _external(blob, ext, conv, size, timeout_s)
        except (OSError, subprocess.SubprocessError) as e:
            log.warning("Chuyển %s bằng %s lỗi: %s", ext, conv.label, e)
            png = None
        if png:
            return png, ""
    if ext == ".emf" and (png := emf_embedded_bitmap(blob)):
        return png, ""
    if conv.kind == "builtin":
        return None, (
            (
                f"{ext[1:].upper()} vẽ vector, cần LibreOffice hoặc Inkscape để "
                "chuyển sang PNG"
            )
            if ext in (".emf", ".wmf")
            else f"{ext[1:].upper()} cần LibreOffice hoặc Inkscape"
        )
    return None, f"{conv.label} không chuyển được {ext[1:].upper()}"


def _external(
    blob: bytes, ext: str, conv: Converter, size: tuple[int, int] | None, timeout_s: int
) -> bytes | None:
    with tempfile.TemporaryDirectory(prefix="doc-audit-img-") as tmp:
        src, out_dir = Path(tmp) / f"figure{ext}", Path(tmp) / "out"
        out_dir.mkdir()
        src.write_bytes(blob)
        if conv.kind == "libreoffice":
            # profile riêng: không đụng (và không bị khoá bởi) LibreOffice đang mở của
            # người dùng
            base = [
                conv.path,
                f"-env:UserInstallation=file://{Path(tmp) / 'profile'}",
                "--headless",
                "--convert-to",
            ]
            attempts = []
            if size:
                opts = (
                    'png:draw_png_Export:{"PixelWidth":{"type":"long","value":"%s"},'
                    '"PixelHeight":{"type":"long","value":"%s"}}'
                )
                attempts.append(
                    [
                        *base,
                        opts.replace("%s", str(size[0]), 1).replace(
                            "%s", str(size[1]), 1
                        ),
                        "--outdir",
                        str(out_dir),
                        str(src),
                    ]
                )
            attempts.append(
                base + ["png", "--outdir", str(out_dir), str(src)]
            )  # LibreOffice cũ: kích thước mặc định
            for cmd in attempts:
                subprocess.run(cmd, capture_output=True, timeout=timeout_s, check=False)
                if (out := out_dir / "figure.png").exists() and out.stat().st_size:
                    return out.read_bytes()
            return None
        out = out_dir / "figure.png"
        cmd = [conv.path, str(src), "--export-type=png", f"--export-filename={out}"]
        if size:
            cmd.append(f"--export-width={size[0]}")
        subprocess.run(cmd, capture_output=True, timeout=timeout_s, check=False)
        return out.read_bytes() if out.exists() and out.stat().st_size else None


def target_size(blob: bytes, ext: str, width_px: int) -> tuple[int, int] | None:
    """Kích thước xuất giữ tỷ lệ khung của ảnh vector; None nếu không đọc được
    header."""
    try:
        if (
            ext == ".emf"
            and len(blob) >= 40
            and struct.unpack_from("<I", blob, 0)[0] == 1
        ):
            left, top, right, bottom = struct.unpack_from(
                "<4i", blob, 24
            )  # rclFrame, đơn vị 0.01 mm
        elif ext == ".wmf" and blob[:4] == b"\xd7\xcd\xc6\x9a":
            left, top, right, bottom = struct.unpack_from(
                "<4h", blob, 6
            )  # header placeable
        else:
            return None
    except struct.error:
        return None
    w, h = abs(right - left), abs(bottom - top)
    if not w or not h:
        return None
    if h > w:  # hình đứng: giới hạn theo cạnh dài
        return max(1, round(width_px * w / h)), width_px
    return width_px, max(1, round(width_px * h / w))


# ---------------------------------------- EMF -> bitmap nhúng (không cần công cụ ngoài)

EMR_EOF, EMR_STRETCHDIBITS = 14, 81


def emf_embedded_bitmap(blob: bytes, min_pixels: int = 10_000) -> bytes | None:
    """Ảnh bitmap lớn nhất nhúng trong EMF (EMR_STRETCHDIBITS, 24/32 bit không nén) ->
    PNG."""
    best: tuple[int, bytes] | None = None
    pos = 0
    while pos + 8 <= len(blob):
        rtype, rsize = struct.unpack_from("<II", blob, pos)
        if rsize < 8 or pos + rsize > len(blob):
            break
        if rtype == EMR_STRETCHDIBITS and rsize >= 80:
            off_bmi, _, off_bits, cb_bits = struct.unpack_from("<4I", blob, pos + 48)
            png = _dib_to_png(
                blob[pos + off_bmi : pos + rsize],
                blob[pos + off_bits : pos + off_bits + cb_bits],
            )
            if png and (best is None or png[0] > best[0]):
                best = png
        if rtype == EMR_EOF:
            break
        pos += rsize
    return best[1] if best and best[0] >= min_pixels else None


def _dib_to_png(bmi: bytes, bits: bytes) -> tuple[int, bytes] | None:
    if len(bmi) < 40:
        return None
    _, width, height, _, bpp, compression = struct.unpack_from("<IiiHHI", bmi, 0)
    if bpp not in (24, 32) or compression not in (0, 3) or width <= 0 or height == 0:
        return None
    h = abs(height)
    stride = ((width * bpp + 31) // 32) * 4
    if len(bits) < stride * h:
        return None
    step = bpp // 8
    rows = []
    for y in range(h):
        src_y = h - 1 - y if height > 0 else y  # DIB dương: lưu từ dưới lên
        row = bits[src_y * stride : src_y * stride + width * step]
        rgb = bytearray(width * 3)
        rgb[0::3], rgb[1::3], rgb[2::3] = (
            row[2::step],
            row[1::step],
            row[0::step],
        )  # BGR(A) -> RGB
        rows.append(b"\x00" + bytes(rgb))
    return width * h, _png(width, h, b"".join(rows))


def _png(w: int, h: int, raw: bytes) -> bytes:
    def chunk(t: bytes, d: bytes) -> bytes:
        return (
            struct.pack(">I", len(d))
            + t
            + d
            + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
        )

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw, 6))
        + chunk(b"IEND", b"")
    )
