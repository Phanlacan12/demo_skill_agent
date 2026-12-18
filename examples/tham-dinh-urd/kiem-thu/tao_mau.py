"""Sinh cặp URD + SRS bịa, đủ khuôn BM_URD, cho test và smoke.

python tao_mau.py <thư mục>     # ghi urd.docx, srs.docx
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from docx import Document

PRODUCT = "VNPT Mẫu"
NFR = [
    ("Yêu cầu bảo mật, phân quyền", "BM01", "Khoá tài khoản sau 5 lần sai mật khẩu"),
    ("Yêu cầu sao lưu và phục hồi", "SL01", "Sao lưu 1 lần mỗi ngày, RTO 4 giờ"),
    (
        "Yêu cầu về tính khả dụng",
        "KD01",
        "Giao diện tiếng Việt, hỗ trợ Chrome 120 trở lên",
    ),
    ("Yêu cầu về tính ổn định", "OD01", "Độ sẵn sàng của ứng dụng 99,5% mỗi tháng"),
    ("Yêu cầu về hiệu năng", "HN01", "500 người dùng đồng thời, tra cứu dưới 3 giây"),
    ("Yêu cầu về tính hỗ trợ", "HT01", "Phản hồi yêu cầu hỗ trợ trong 30 phút"),
    ("Yêu cầu về ràng buộc thiết kế", "TK01", "Java 21, PostgreSQL 16"),
    ("Yêu cầu về giao tiếp", "GT01", "REST API qua HTTPS"),
]
REQUIREMENTS = [
    ("Quản lý hồ sơ", "UR01", "Tạo hồ sơ", "Chuyên viên"),
    ("Quản lý hồ sơ", "UR02", "Duyệt hồ sơ", "Lãnh đạo"),
    ("Báo cáo", "UR04", "Xem báo cáo hồ sơ", "Lãnh đạo"),
]


def table(doc: Any, rows: list[list[str]]) -> None:
    """Thêm một bảng."""
    t = doc.add_table(rows=len(rows), cols=len(rows[0]))
    for cells, row in zip(t.rows, rows):
        for cell, text in zip(cells.cells, row):
            cell.text = text


def front(doc: Any, code: str, title: str) -> None:
    """Bìa, bảng ký, lịch sử thay đổi."""
    doc.add_paragraph(f"{title} {PRODUCT}")
    table(
        doc,
        [["Mã số:", code], ["Phiên bản:", "1.0.0"], ["Ngày hiệu lực:", "10/03/2026"]],
    )
    doc.add_paragraph("")
    table(
        doc,
        [
            ["", "Họ và tên", "Chức danh", "Ngày, tháng", "Ký tên"],
            ["Soạn thảo", "Nguyễn Văn A", "BA", "01/03/2026", ""],
            ["Xem xét", "Trần Thị B", "Trưởng nhóm", "03/03/2026", ""],
            ["Thẩm định", "Lê Văn C", "PM", "05/03/2026", ""],
            ["Phê chuẩn", "Phạm Thị D", "PdM", "08/03/2026", ""],
        ],
    )
    doc.add_paragraph("LỊCH SỬ THAY ĐỔI")
    table(
        doc,
        [
            ["STT", "Phiên bản", "Người thực hiện", "Nội dung thay đổi"],
            ["1", "1.0.0", "Nguyễn Văn A", "Khởi tạo"],
        ],
    )


def nfr(doc: Any) -> None:
    """Chương phi chức năng."""
    doc.add_heading("CÁC YÊU CẦU PHI CHỨC NĂNG", 1)
    for name, code, text in NFR:
        doc.add_heading(name, 2)
        table(doc, [["Mã", "Yêu cầu"], [code, text]])


def description(name: str, actor: str) -> str:
    """Mô tả yêu cầu đủ 5 phần."""
    return (
        f"Phát biểu yêu cầu: Cho phép {actor} {name.lower()}.\n"
        "Thông tin đầu vào: Mã hồ sơ (chuỗi, tối đa 20 ký tự, bắt buộc)\n"
        "Thông tin đầu ra: Hồ sơ đã ghi nhận\n"
        "Chức năng xử lý: Kiểm tra quyền rồi ghi dữ liệu\n"
        "Các ngoại lệ: Mã trống thì báo “Mã hồ sơ không được để trống”. "
        "Liên hệ hotro@example.com"
    )


def urd(path: Path) -> Path:
    """URD mẫu: mã nhảy UR02 -> UR04, bước duyệt có nhánh từ chối."""
    doc = Document()
    front(doc, "MAU_URD", "ĐẶC TẢ YÊU CẦU NGƯỜI SỬ DỤNG")
    doc.add_heading("TỔNG QUAN", 1)
    doc.add_heading("Mục đích", 2)
    doc.add_paragraph("Tài liệu mô tả yêu cầu người dùng của hệ thống quản lý hồ sơ.")
    doc.add_heading("Phạm vi", 2)
    doc.add_paragraph("Phân hệ Quản lý hồ sơ và Báo cáo, làm căn cứ xây dựng SRS.")
    doc.add_heading("Tài liệu liên quan", 2)
    table(doc, [["STT", "Tên tài liệu", "Tên file"], ["1", "SRS", "srs.docx"]])
    doc.add_heading("Giải thích từ ngữ và các chữ viết tắt", 2)
    table(doc, [["Thuật ngữ", "Ý nghĩa"], ["HS", "Hồ sơ"]])
    doc.add_heading("TỔNG QUAN HỆ THỐNG", 1)
    doc.add_heading("Mục tiêu hệ thống", 2)
    table(
        doc,
        [
            ["STT", "Mã mục tiêu", "Tên mục tiêu"],
            ["1", "MT01", "Số hoá quản lý hồ sơ, giảm 50% thời gian xử lý"],
            ["2", "MT02", "Cung cấp báo cáo cho lãnh đạo"],
        ],
    )
    doc.add_heading("Đối tượng người dùng của hệ thống", 2)
    table(
        doc,
        [
            ["STT", "Tên đối tượng", "Mô tả", "Lợi ích mong đợi"],
            ["1", "Chuyên viên", "Nhập hồ sơ", "Nhập nhanh"],
            ["2", "Lãnh đạo", "Duyệt hồ sơ", "Theo dõi được tiến độ"],
        ],
    )
    doc.add_heading("QUY TRÌNH NGHIỆP VỤ", 1)
    doc.add_heading("Quy trình nghiệp vụ chi tiết", 2)
    table(
        doc,
        [
            ["Mã bước thực hiện", "Tên bước", "Người thực hiện", "Diễn giải"],
            ["QLHS.01", "Tạo hồ sơ", "Chuyên viên", "Nhập thông tin hồ sơ"],
            ["QLHS.02", "Duyệt hồ sơ", "Lãnh đạo", "Duyệt, hoặc từ chối để bổ sung"],
        ],
    )
    doc.add_heading("YÊU CẦU CHỨC NĂNG", 1)
    current = ""
    for module, code, name, actor in REQUIREMENTS:
        if module != current:
            doc.add_heading(f"Phân hệ {module}", 2)
            current = module
        doc.add_heading(name, 3)
        header = ["STT", "Mã yêu cầu", "Tên yêu cầu", "Mô tả", "Mức độ ưu tiên"]
        header += ["Mức độ quan trọng", "Đối tượng liên quan"]
        row = ["1", code, name, description(name, actor), "Cao", "Cao", actor]
        table(doc, [header, row])
    nfr(doc)
    doc.add_heading("TIÊU CHUẨN NGHIỆM THU", 1)
    doc.add_paragraph("100% yêu cầu mức Cao được kiểm thử đạt.")
    doc.save(str(path))
    return path


def srs(path: Path) -> Path:
    """SRS mẫu: thiếu UR04."""
    doc = Document()
    front(doc, "MAU_SRS", "ĐẶC TẢ YÊU CẦU PHẦN MỀM")
    doc.add_heading("TỔNG QUAN", 1)
    doc.add_heading("Giải thích từ ngữ", 2)
    table(doc, [["Thuật ngữ", "Ý nghĩa"], ["HS", "Hồ sơ"]])
    doc.add_heading("ĐẶC TẢ YÊU CẦU CHỨC NĂNG", 1)
    for _, code, name, actor in REQUIREMENTS[:2]:
        doc.add_heading(f"Chức năng {name}", 2)
        table(doc, [["Mã UC", "Mã yêu cầu URD"], [f"UC-{name}", code]])
        table(
            doc,
            [["STT", "Đối tượng", "Hoạt động"], ["1", actor, f"Bấm {name}"]],
        )
    nfr(doc)
    doc.save(str(path))
    return path


def make(folder: str | Path) -> tuple[Path, Path]:
    """Ghi urd.docx, srs.docx vào folder."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    return urd(folder / "urd.docx"), srs(folder / "srs.docx")


if __name__ == "__main__":
    print(*make(sys.argv[1] if len(sys.argv) > 1 else "."), sep="\n")
