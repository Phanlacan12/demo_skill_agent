"""Bộ tài liệu bịa cho agent doc-audit: SAD + LLD (.docx), sizing (.xlsx).

Mỗi section mà checklist kiểm bằng code (`method: section_present`) đều có mặt và đủ
dài, bảng sizing có đủ tham số đầu vào và giá trị khai báo, nên 19 tiêu chí do code
chấm đều ra kết luận (không phải "Chưa xét"). Nội dung là văn xuôi thật để LLM giả
(fake_doc_llm.py) trích được câu làm bằng chứng.

    python tao_bo_mau.py <thư mục ra>
"""

from __future__ import annotations

import sys
from pathlib import Path

from docx import Document
from openpyxl import Workbook

SAD = {
    "1. Tổng quan hệ thống": (
        "Hệ thống Quản lý Hồ sơ Mẫu phục vụ tiếp nhận, xử lý và tra cứu hồ sơ trực "
        "tuyến cho người dân và cán bộ nghiệp vụ trên toàn quốc.",
        "Phạm vi gồm cổng dịch vụ công, ứng dụng di động và hệ thống quản trị nội bộ, "
        "kết nối với trục tích hợp dữ liệu quốc gia.",
    ),
    "2. Yêu cầu phi chức năng": (
        "Hệ thống đáp ứng 650 giao dịch mỗi giây tại cao điểm với độ trễ p95 dưới "
        "300 mili giây cho các API tra cứu.",
        "Mức sẵn sàng cam kết 99,9% theo tháng, RTO 4 giờ và RPO 15 phút cho dữ liệu "
        "hồ sơ.",
    ),
    "3. Kiến trúc tổng thể": (
        "Kiến trúc gồm các container: cổng web, API gateway, dịch vụ hồ sơ, dịch vụ "
        "thông báo và cơ sở dữ liệu PostgreSQL có bản sao đọc.",
        "Các dịch vụ giao tiếp đồng bộ qua REST và bất đồng bộ qua hàng đợi Kafka "
        "cho các sự kiện thay đổi trạng thái hồ sơ.",
    ),
    "4. Kiến trúc triển khai": (
        "Hệ thống triển khai trên cụm Kubernetes tại hai trung tâm dữ liệu, mỗi dịch "
        "vụ chạy tối thiểu ba bản sao trên các node khác nhau.",
        "Hạ tầng gồm 20 core CPU và 64 GB RAM cho lớp ứng dụng, lưu trữ 2.000 GB "
        "trên SAN có nhân bản.",
    ),
    "5. Sẵn sàng cao và dự phòng thảm họa (HA/DR)": (
        "Cơ sở dữ liệu chạy chế độ primary và standby đồng bộ trong cùng trung tâm, "
        "nhân bản bất đồng bộ sang trung tâm dự phòng.",
        "Kịch bản chuyển đổi dự phòng được diễn tập mỗi quý và ghi biên bản kết quả.",
    ),
    "6. Bảo mật và an toàn thông tin": (
        "Người dùng xác thực qua hệ thống định danh tập trung theo chuẩn OpenID "
        "Connect, phân quyền theo vai trò cho cán bộ nghiệp vụ.",
        "Dữ liệu được mã hoá khi truyền bằng TLS 1.2 trở lên và mã hoá khi lưu với "
        "khoá quản lý tại HSM.",
    ),
    "7. Giám sát và vận hành": (
        "Mọi dịch vụ xuất metric qua Prometheus, log tập trung về OpenSearch và cảnh "
        "báo gửi qua kênh trực vận hành 24/7.",
        "Quy trình vận hành gồm sao lưu hằng ngày, kiểm tra khôi phục hằng tháng và "
        "theo dõi dung lượng lưu trữ.",
    ),
}

LLD = {
    "1. Thành phần ứng dụng": (
        "Dịch vụ hồ sơ gồm các module tiếp nhận, phân công, xử lý và trả kết quả, mỗi "
        "module là một package riêng với ranh giới rõ ràng.",
        "Các module dùng chung thư viện kiểm tra dữ liệu đầu vào và thư viện ghi sự "
        "kiện nghiệp vụ.",
    ),
    "2. Thiết kế API": (
        "API công khai theo chuẩn REST, mô tả bằng OpenAPI 3, phiên bản hoá qua tiền "
        "tố đường dẫn và xác thực bằng token truy cập.",
        "Mỗi API trả mã lỗi có cấu trúc gồm mã nghiệp vụ, thông điệp và mã truy vết "
        "để hỗ trợ đối soát.",
    ),
    "3. Mô hình dữ liệu và cơ sở dữ liệu": (
        "Cơ sở dữ liệu gồm các bảng hồ sơ, người nộp, lịch sử xử lý và tệp đính kèm, "
        "khoá chính dạng UUID và chỉ mục theo mã hồ sơ.",
        "Bảng lịch sử xử lý được phân vùng theo tháng để giữ hiệu năng truy vấn khi "
        "dữ liệu tăng.",
    ),
    "4. Xử lý lỗi và retry": (
        "Lời gọi sang hệ thống ngoài được retry tối đa ba lần với thời gian chờ tăng "
        "dần, kèm circuit breaker khi tỷ lệ lỗi vượt ngưỡng.",
        "Sự kiện xử lý thất bại được chuyển vào hàng đợi lỗi để cán bộ vận hành xem "
        "xét và xử lý lại.",
    ),
    "5. Ghi log và giám sát": (
        "Log ghi theo định dạng JSON có mã truy vết, không ghi thông tin cá nhân của "
        "người nộp hồ sơ ở mức chi tiết.",
        "Mỗi API có metric số lượt gọi, độ trễ và tỷ lệ lỗi, hiển thị trên bảng điều "
        "khiển của nhóm vận hành.",
    ),
}

SIZING = [
    ("Daily active users (DAU)", 200_000, "người"),
    ("Số request/người dùng/ngày", 50, "request"),
    ("Hệ số cao điểm", 3, ""),
    ("Tỷ lệ tăng trưởng năm", "20%", ""),
    ("TPS per core", 50, "TPS"),
    ("Kích thước bản ghi (KB)", 4, "KB"),
    ("Số ngày lưu trữ", 1825, "ngày"),
    ("Hệ số nhân bản", 2, ""),
    ("Tỷ lệ ghi", "30%", ""),
    ("Số node ứng dụng", 4, "node"),
    ("RAM/node", 16, "GB"),
    ("TPS cao điểm", 650, "TPS"),
    ("Tổng CPU", 20, "core"),
    ("Tổng RAM", 64, "GB"),
    ("Tổng dung lượng", 2000, "GB"),
]


def write_doc(path: Path, title: str, sections: dict[str, tuple[str, str]]) -> Path:
    """Tệp .docx: tiêu đề, mỗi section một Heading 1 và các đoạn văn của nó."""
    doc = Document()
    doc.add_heading(title, level=0)
    for heading, paragraphs in sections.items():
        doc.add_heading(heading, level=1)
        for text in paragraphs:
            doc.add_paragraph(text)
    doc.save(str(path))
    return path


def write_sizing(path: Path) -> Path:
    """Tệp .xlsx: bảng [Thông số, Giá trị, Đơn vị]."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Sizing"
    ws.append(["Thông số", "Giá trị", "Đơn vị"])
    for row in SIZING:
        ws.append(list(row))
    wb.save(str(path))
    return path


def make(out: Path) -> dict[str, Path]:
    """Ghi bộ mẫu vào `out`; trả {mã ô đầu vào: đường dẫn tệp}."""
    out.mkdir(parents=True, exist_ok=True)
    return {
        "sad": write_doc(out / "SAD.docx", "Tài liệu Kiến trúc Giải pháp", SAD),
        "lld": write_doc(out / "LLD.docx", "Tài liệu Thiết kế Chi tiết", LLD),
        "sizing": write_sizing(out / "Sizing.xlsx"),
    }


if __name__ == "__main__":
    for key, file in make(Path(sys.argv[1] if len(sys.argv) > 1 else "mau")).items():
        print(f"{key}: {file}")
