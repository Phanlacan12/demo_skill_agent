"""Sinh urd_checklist_rules.json từ checklist Excel thẩm định URD/SRS/PRD.

Usage:
    python build_urd_rules.py <Checklist_tham_dinh_URD_SRS_PRD.xlsx> [output.json]

Nội dung, hướng dẫn, mức độ, áp dụng: đọc nguyên văn từ sheet "URD".
check_type, cross_docs, external_docs, section_ref, heading_hints, red_flags: bổ sung
trong OVERRIDES.

Phạm vi skill: chỉ nạp URD (bắt buộc) và SRS (đối chiếu).
  cross_docs    = tài liệu skill nạp để đối chiếu (chỉ "SRS").
  external_docs = tài liệu checklist yêu cầu nhưng skill KHÔNG nạp (STRATEGY, PRD,
                  URD_prev): agent chấm phần kiểm được trong URD, phần còn lại để
                  người thẩm định đối chiếu.
"""

import json
import sys
from pathlib import Path

import openpyxl

SHEET = "URD"

# Vị trí tìm bằng chứng trong URD (theo cấu trúc BM_URD: Tổng quan / Tổng quan hệ thống
# / Quy trình nghiệp vụ / Yêu cầu chức năng / Yêu cầu phi chức năng / Tiêu chuẩn nghiệm
# thu). cross_docs: tài liệu skill nạp kèm để đối chiếu (chỉ SRS).
# external_docs: tài liệu ngoài phạm vi skill: STRATEGY = chiến lược sản phẩm, PRD,
# URD_prev = URD phiên bản trước.
FR = ["yêu cầu chức năng"]
NFR = ["phi chức năng"]
SIGN = ["soạn thảo", "xem xét", "thẩm định", "phê chuẩn"]
OVERRIDES = {
    # --- A. Kiểm soát tài liệu và hình thức ---
    "URD-A01": dict(
        check_type="doc_structure",
        section_ref="Toàn bộ cấu trúc chương mục (so với BM_URD)",
        heading_hints=[],
        red_flags=[],
    ),
    "URD-A02": dict(
        check_type="doc_content",
        section_ref="Trang bìa",
        heading_hints=["trang bìa"],
        red_flags=[
            "[Tên hệ thống]",
            "[Tên sản phẩm]",
            "[Mã số]",
            "[Phiên bản]",
            "[Ngày hiệu lực]",
            "<",
            "xx/xx/xxxx",
        ],
    ),
    "URD-A03": dict(
        check_type="cross_doc",
        section_ref="Trang bìa (Mã số)",
        cross_docs=["SRS"],
        heading_hints=["trang bìa"],
        red_flags=["[Mã số]", "XXX"],
    ),
    "URD-A04": dict(
        check_type="cross_doc",
        section_ref="Trang bìa; dòng cuối Lịch sử thay đổi; tên file",
        cross_docs=["SRS"],
        heading_hints=["lịch sử thay đổi"],
        red_flags=["x.y.z", "[Phiên bản]"],
    ),
    "URD-A05": dict(
        check_type="doc_content",
        section_ref="Bảng ký (trang ký duyệt)",
        heading_hints=SIGN,
        red_flags=["[Họ tên]", "[Chức danh]", "xx/xx/xxxx"],
    ),
    "URD-A06": dict(
        check_type="cross_doc",
        section_ref="Bảng ký (trang ký duyệt)",
        cross_docs=["SRS"],
        heading_hints=SIGN,
        red_flags=[],
    ),
    "URD-A07": dict(
        check_type="doc_content",
        section_ref="Bảng ký; Trang bìa (Ngày hiệu lực)",
        heading_hints=["soạn thảo", "phê chuẩn"],
        red_flags=["xx/xx/xxxx"],
    ),
    "URD-A08": dict(
        check_type="cross_doc",
        section_ref="Bảng Lịch sử thay đổi",
        cross_docs=["SRS"],
        heading_hints=["lịch sử thay đổi"],
        red_flags=["Cập nhật phiên bản", "Cập nhật tài liệu", "Chỉnh sửa"],
    ),
    "URD-A09": dict(
        check_type="doc_structure",
        section_ref="Mục lục, Mục lục hình, Mục lục bảng",
        heading_hints=["mục lục"],
        red_flags=["Error! Bookmark not defined", "Lỗi! Không tìm thấy"],
    ),
    "URD-A10": dict(
        check_type="doc_structure",
        section_ref="Toàn văn (cấu trúc heading)",
        heading_hints=[],
        red_flags=[],
    ),
    "URD-A11": dict(
        check_type="doc_structure",
        section_ref="Chú thích hình, bảng trong toàn văn",
        heading_hints=[],
        red_flags=["Hình x", "Bảng x", "Error! Reference source not found"],
    ),
    "URD-A12": dict(
        check_type="doc_content",
        section_ref="Toàn văn",
        heading_hints=[],
        red_flags=["[", "]", "<", ">", "[v4.3]", "TBD", "TODO"],
    ),
    "URD-A13": dict(
        check_type="doc_content",
        section_ref="Toàn văn, chú ý phi chức năng, kiến trúc, đặc tính",
        heading_hints=NFR,
        red_flags=[],
    ),
    "URD-A14": dict(
        check_type="tool",
        section_ref="Toàn văn (kết quả spellcheck.json)",
        heading_hints=[],
        red_flags=[],
    ),
    "URD-A15": dict(
        check_type="doc_content",
        section_ref="Tổng quan › Tài liệu liên quan",
        heading_hints=["tài liệu liên quan", "tài liệu tham khảo"],
        red_flags=["Không có", "N/A"],
    ),
    "URD-A16": dict(
        check_type="cross_doc",
        section_ref="Tổng quan › Giải thích từ ngữ và chữ viết tắt",
        cross_docs=["SRS"],
        heading_hints=["thuật ngữ", "viết tắt", "giải thích từ ngữ"],
        red_flags=[],
    ),
    "URD-A17": dict(
        check_type="external_info",
        section_ref="Tài liệu liên quan; các chỗ viện dẫn văn bản",
        heading_hints=["tài liệu liên quan"],
        red_flags=[],
    ),
    # --- B. Tổng quan ---
    "URD-B01": dict(
        check_type="doc_content",
        section_ref="Tổng quan › Mục đích",
        heading_hints=["mục đích"],
        red_flags=[],
    ),
    "URD-B02": dict(
        check_type="doc_content",
        section_ref="Tổng quan › Phạm vi",
        heading_hints=["phạm vi"],
        red_flags=[],
    ),
    # --- C. Tổng quan hệ thống ---
    "URD-C01": dict(
        check_type="doc_content",
        section_ref="Tổng quan hệ thống › Mục tiêu hệ thống",
        heading_hints=["mục tiêu hệ thống", "mục tiêu"],
        red_flags=[],
    ),
    "URD-C02": dict(
        check_type="doc_content",
        section_ref="Tổng quan hệ thống › Mục tiêu hệ thống",
        heading_hints=["mục tiêu hệ thống", "mục tiêu"],
        red_flags=[],
    ),
    "URD-C03": dict(
        check_type="doc_content",
        section_ref="Mục tiêu hệ thống ↔ Yêu cầu chức năng (trace goal_to_reqs)",
        heading_hints=["mục tiêu hệ thống", "mục tiêu"],
        red_flags=[],
    ),
    "URD-C04": dict(
        check_type="cross_doc",
        section_ref="Tổng quan hệ thống › Đối tượng người dùng / Tác nhân",
        cross_docs=["SRS"],
        heading_hints=["đối tượng người dùng", "tác nhân"],
        red_flags=[],
    ),
    "URD-C05": dict(
        check_type="doc_content",
        section_ref="Bảng tác nhân; quy trình; cột tác nhân của yêu cầu",
        heading_hints=["đối tượng người dùng", "tác nhân"],
        red_flags=[],
    ),
    "URD-C06": dict(
        check_type="conditional",
        section_ref="Tổng quan hệ thống › Mô hình vai trò, phân quyền",
        heading_hints=["đối tượng người dùng", "phân quyền", "vai trò"],
        red_flags=[],
    ),
    # --- D. Quy trình nghiệp vụ ---
    "URD-D01": dict(
        check_type="doc_content",
        section_ref="Quy trình nghiệp vụ › Quy trình nghiệp vụ tổng thể",
        heading_hints=["quy trình nghiệp vụ tổng thể", "quy trình tổng thể"],
        red_flags=[],
    ),
    "URD-D02": dict(
        check_type="doc_content",
        section_ref="Quy trình nghiệp vụ › Quy trình nghiệp vụ chi tiết",
        heading_hints=["quy trình nghiệp vụ chi tiết"],
        red_flags=[],
    ),
    "URD-D03": dict(
        check_type="doc_content",
        section_ref="Quy trình nghiệp vụ › bảng mô tả bước (mã bước)",
        heading_hints=["quy trình nghiệp vụ"],
        red_flags=[],
    ),
    "URD-D04": dict(
        check_type="doc_content",
        section_ref="Quy trình nghiệp vụ (vòng đời, nhánh ngoại lệ)",
        heading_hints=["quy trình nghiệp vụ"],
        red_flags=[],
    ),
    "URD-D05": dict(
        check_type="doc_content",
        section_ref="Bước quy trình ↔ Yêu cầu chức năng (trace step_to_reqs)",
        heading_hints=["quy trình nghiệp vụ"],
        red_flags=[],
    ),
    # --- E. Yêu cầu chức năng ---
    "URD-E01": dict(
        check_type="doc_content",
        section_ref="Yêu cầu chức năng › sơ đồ phân rã chức năng",
        heading_hints=FR + ["phân rã chức năng"],
        red_flags=[],
    ),
    "URD-E02": dict(
        check_type="doc_content",
        section_ref="Yêu cầu chức năng (cấu trúc Phân hệ → Module → Chức năng)",
        heading_hints=FR,
        red_flags=[],
    ),
    "URD-E03": dict(
        check_type="doc_content",
        section_ref="Yêu cầu chức năng › cột Mã yêu cầu",
        heading_hints=FR,
        red_flags=[],
    ),
    "URD-E04": dict(
        check_type="doc_content",
        section_ref="Yêu cầu chức năng › mã khuyết, ghi chú loại bỏ",
        heading_hints=FR,
        red_flags=[],
    ),
    "URD-E05": dict(
        check_type="doc_content",
        section_ref="Yêu cầu chức năng › bảng mô tả từng yêu cầu (5 phần)",
        heading_hints=FR,
        red_flags=[],
    ),
    "URD-E06": dict(
        check_type="doc_content",
        section_ref="Yêu cầu chức năng › Thông tin đầu vào",
        heading_hints=FR,
        red_flags=[],
    ),
    "URD-E07": dict(
        check_type="doc_content",
        section_ref="Yêu cầu chức năng › Các ngoại lệ",
        heading_hints=FR,
        red_flags=["N/A"],
    ),
    "URD-E08": dict(
        check_type="doc_content",
        section_ref="Yêu cầu chức năng › Mức độ ưu tiên, quan trọng, tác nhân",
        heading_hints=FR,
        red_flags=[],
    ),
    "URD-E09": dict(
        check_type="doc_content",
        section_ref="Yêu cầu chức năng › Phát biểu yêu cầu",
        heading_hints=FR,
        red_flags=["thân thiện", "nhanh", "v.v.", "…", "dễ sử dụng", "tối ưu"],
    ),
    "URD-E10": dict(
        check_type="doc_content",
        section_ref="Yêu cầu chức năng (toàn chương)",
        heading_hints=FR,
        red_flags=[],
    ),
    "URD-E11": dict(
        check_type="conditional",
        section_ref="Yêu cầu chức năng (đánh dấu Thêm mới/Sửa đổi/Giữ nguyên/Loại bỏ)",
        external_docs=["URD_prev"],
        heading_hints=FR,
        red_flags=[],
    ),
    "URD-E12": dict(
        check_type="doc_content",
        section_ref="Yêu cầu chức năng; Yêu cầu hiệu năng (chức năng trọng yếu)",
        heading_hints=FR + ["hiệu năng"],
        red_flags=[],
    ),
    "URD-E13": dict(
        check_type="conditional",
        section_ref="Yêu cầu chức năng ↔ chức năng đã công bố (PRD, salekit)",
        external_docs=["PRD"],
        heading_hints=FR,
        red_flags=[],
    ),
    "URD-E14": dict(
        check_type="conditional",
        section_ref="Lịch sử thay đổi; phiên bản (mức x/y/z)",
        external_docs=["URD_prev"],
        heading_hints=["lịch sử thay đổi"],
        red_flags=[],
    ),
    # --- F. Yêu cầu phi chức năng ---
    "URD-F01": dict(
        check_type="doc_structure",
        section_ref="Các yêu cầu phi chức năng (12 nhóm)",
        heading_hints=NFR,
        red_flags=[],
    ),
    "URD-F02": dict(
        check_type="doc_content",
        section_ref="Các yêu cầu phi chức năng › cột Mã",
        heading_hints=NFR,
        red_flags=[],
    ),
    "URD-F03": dict(
        check_type="cross_doc",
        section_ref="Các yêu cầu phi chức năng › chỉ tiêu định lượng",
        cross_docs=["SRS"],
        heading_hints=NFR,
        red_flags=["nhanh", "ổn định", "đáp ứng tốt", "cao", "liên tục"],
    ),
    "URD-F04": dict(
        check_type="doc_content",
        section_ref="Các yêu cầu phi chức năng › tính ổn định, khả dụng",
        heading_hints=NFR,
        red_flags=["Data Center", "DC", "uptime hạ tầng"],
    ),
    "URD-F05": dict(
        check_type="doc_content",
        section_ref="Các yêu cầu phi chức năng › bảo mật, phân quyền",
        heading_hints=NFR + ["bảo mật"],
        red_flags=[],
    ),
    "URD-F06": dict(
        check_type="cross_doc",
        section_ref="Các yêu cầu phi chức năng › ràng buộc thiết kế, giao tiếp",
        cross_docs=["SRS"],
        heading_hints=NFR + ["ràng buộc thiết kế"],
        red_flags=["Internet Explorer", "IE", "Windows XP", "Flash"],
    ),
    "URD-F07": dict(
        check_type="doc_content",
        section_ref="Các yêu cầu phi chức năng › giao tiếp",
        heading_hints=NFR + ["giao tiếp"],
        red_flags=[],
    ),
    # --- G. Đối chiếu tài liệu chiến lược (ngoài phạm vi skill: chấm phần có trong URD,
    # còn lại người thẩm định đối chiếu) ---
    "URD-G01": dict(
        check_type="external_doc",
        section_ref="Tài liệu chiến lược (bảng ký, hiệu lực, lộ trình)",
        external_docs=["STRATEGY"],
        heading_hints=[],
        red_flags=[],
    ),
    "URD-G02": dict(
        check_type="external_doc",
        section_ref="Tổng quan › Tài liệu liên quan",
        external_docs=["STRATEGY"],
        heading_hints=["tài liệu liên quan"],
        red_flags=[],
    ),
    "URD-G03": dict(
        check_type="external_doc",
        section_ref="Trang bìa (tên, mã sản phẩm, phiên bản)",
        external_docs=["STRATEGY"],
        heading_hints=[],
        red_flags=[],
    ),
    "URD-G04": dict(
        check_type="external_doc",
        section_ref="Yêu cầu chức năng ↔ phân hệ, tính năng trong chiến lược",
        external_docs=["STRATEGY"],
        heading_hints=FR,
        red_flags=[],
    ),
    "URD-G05": dict(
        check_type="external_doc",
        section_ref="Tổng quan hệ thống › Mục tiêu hệ thống",
        external_docs=["STRATEGY"],
        heading_hints=["mục tiêu hệ thống", "mục tiêu"],
        red_flags=[],
    ),
    "URD-G06": dict(
        check_type="external_doc",
        section_ref="Tổng quan hệ thống › Đối tượng người dùng",
        external_docs=["STRATEGY"],
        heading_hints=["đối tượng người dùng", "tác nhân"],
        red_flags=[],
    ),
    "URD-G07": dict(
        check_type="external_doc",
        section_ref="Phi chức năng › ràng buộc thiết kế",
        external_docs=["STRATEGY"],
        heading_hints=["ràng buộc thiết kế"] + NFR,
        red_flags=[],
    ),
    "URD-G08": dict(
        check_type="external_doc",
        section_ref="Yêu cầu chức năng (chức năng ngoài chiến lược)",
        external_docs=["STRATEGY"],
        heading_hints=FR,
        red_flags=[],
    ),
}

# scope: nơi bước 1 lấy bằng chứng.
#   front_matter = phần trước heading cấp 1 đầu tiên (bìa, bảng ký, lịch sử thay đổi,
#                  mục lục) + header/footer
#   document     = quét toàn văn (heading list, chú thích hình/bảng, red flags)
#   section      = text dưới heading khớp heading_hints
SCOPE_FRONT = {
    "URD-A02",
    "URD-A03",
    "URD-A04",
    "URD-A05",
    "URD-A06",
    "URD-A07",
    "URD-A08",
    "URD-A09",
    "URD-E14",
    "URD-G01",
    "URD-G03",
}
SCOPE_DOC = {
    "URD-A01",
    "URD-A10",
    "URD-A11",
    "URD-A12",
    "URD-A13",
    "URD-A14",
    "URD-A17",
}


def _scope(rule_id: str) -> str:
    if rule_id in SCOPE_FRONT:
        return "front_matter"
    if rule_id in SCOPE_DOC:
        return "document"
    return "section"


HEADER = {
    "document_type": "URD",
    "template_ref": (
        "Biểu mẫu BM_URD hiện hành của công ty (chưa có file mẫu; section_ref "
        "theo cấu trúc chương URD thường gặp)"
    ),
    "checklist_ref": "Checklist_tham_dinh_URD_SRS_PRD v1.0.xlsx (sheet URD)",
    "input_docs": {
        "required": ["URD"],
        "cross_check": ["SRS"],
        "external": ["STRATEGY", "PRD", "URD_prev"],
        "note": (
            "Skill chỉ nạp URD và SRS. Tài liệu chiến lược (nhóm G), PRD (E13) và "
            "URD bản trước (E11, E14) nằm ngoài phạm vi: agent chấm phần kiểm "
            "được trong URD, phần cần đối chiếu tài liệu đó ghi 'Cần người kiểm "
            "tra' để người thẩm định xác nhận."
        ),
    },
    "product_types": ["Mới", "Nâng cấp"],
    "applies_to_rule": (
        "'Tất cả' và 'Mới, Nâng cấp' áp dụng cho cả SPDV mới và nâng cấp; 'Nâng "
        "cấp' chỉ áp dụng khi SPDV nâng cấp, SPDV mới → N/A kèm lý do."
    ),
    "levels": {
        "Chính": (
            "Thiếu hoặc sai nội dung cốt lõi, sai biểu mẫu, không truy vết được, "
            "số liệu mâu thuẫn, sao chép sản phẩm khác, URD không đáp ứng tính "
            "năng trong tài liệu chiến lược; phải sửa trước khi phê duyệt."
        ),
        "Phụ": "Lỗi hình thức, trình bày, chính tả; sửa trong lần cập nhật tài liệu.",
    },
    "verdicts": ["Đạt", "Không đạt", "N/A", "Cần người kiểm tra"],
    "verdict_rules": {
        "Đạt": "Ghi vị trí bằng chứng (mục, trang, mã yêu cầu).",
        "Không đạt": "Ghi vị trí và yêu cầu chỉnh sửa cụ thể.",
        "N/A": (
            "Ghi lý do (vd tiêu chí 'Nâng cấp' với SPDV mới, mục 'nếu có' không "
            "áp dụng)."
        ),
        "Cần người kiểm tra": (
            "Ghi nội dung cần xác nhận (vd thiếu tài liệu đối chiếu, cần công cụ "
            "ngoài)."
        ),
    },
    "conclusion_rules": [
        {"if": "còn tiêu chí chưa đánh giá", "then": "CHƯA HOÀN THÀNH"},
        {"if": ">=1 tiêu chí Chính = Không đạt", "then": "KHÔNG ĐẠT"},
        {"if": "chỉ có tiêu chí Phụ = Không đạt", "then": "ĐẠT CÓ ĐIỀU KIỆN"},
        {"else": "ĐẠT"},
    ],
    "pass_rate": "Đạt / (Đạt + Không đạt), không tính N/A",
    "legal_refs": [
        "QĐ 226/VNPT-IT-CLGSP ngày 05/7/2018 (quản lý số hiệu phiên bản phần mềm)",
        "QĐ 910/QĐ-VNPT IT-CLGSP ngày 11/6/2026 (Quy trình phát triển phần mềm "
        "DevSecOps, AI-First)",
        "QĐ 1096/QĐ-VNPT IT-CLGSP ngày 10/7/2026 (Quy trình Kiểm định SPPM lần 4, "
        "mục 1.3.5)",
        "CV 332/CV-CLGSP ngày 22/12/2023 (kịch bản đánh giá SLA)",
    ],
    "check_types": {
        "doc_structure": "Kiểm tra cấu trúc, đánh số, mục lục trong chính URD.",
        "doc_content": "Kiểm tra nội dung có mặt và đủ trong chính URD.",
        "cross_doc": (
            "Phải đối chiếu với SRS (cross_docs); không nạp SRS → không được Đạt."
        ),
        "external_doc": (
            "Cần tài liệu ngoài phạm vi skill (external_docs: STRATEGY, PRD, "
            "URD_prev): chấm phần có trong URD, URD sai → Không đạt, còn lại → "
            "Cần người kiểm tra; không bao giờ Đạt."
        ),
        "conditional": (
            "Chỉ áp dụng khi điều kiện đúng (nâng cấp, 'nếu có'); không áp dụng → "
            "N/A kèm lý do. Có external_docs thì áp thêm quy tắc external_doc."
        ),
        "tool": (
            "Kiểm bằng công cụ chạy ở bước 0 (A14: spellcheck.py — spylls + "
            "hunspell-vi + en_US); agent lọc báo nhầm và kết luận."
        ),
        "external_info": "Cần thông tin ngoài tài liệu (vd hiệu lực văn bản pháp lý).",
    },
}


def build(xlsx: Path) -> dict:
    ws = openpyxl.load_workbook(xlsx, data_only=True)[SHEET]
    rules, group = [], ""
    for row in ws.iter_rows(min_row=5, values_only=True):
        stt, code, content, guide, level, applies = (row + (None,) * 6)[:6]
        if (
            stt and not code and isinstance(stt, str)
        ):  # dòng tiêu đề nhóm, vd "A. Kiểm soát tài liệu..."
            group = stt.strip()
            continue
        if not code:
            continue
        code = code.strip()
        ov = OVERRIDES.get(code)
        if ov is None:
            raise KeyError(f"Thiếu OVERRIDES cho {code}")
        rules.append(
            {
                "rule_id": code,
                "section": group,
                "section_ref": ov["section_ref"],
                "description": (content or "").strip(),
                "check_guide": (guide or "").strip(),
                "level": (level or "").strip(),
                "applies_to": (applies or "").strip(),
                "scope": _scope(code),
                "check_type": ov["check_type"],
                "cross_docs": ov.get("cross_docs", []),
                "external_docs": ov.get("external_docs", []),
                "heading_hints": ov["heading_hints"],
                "code_targets": [],
                "red_flags": ov["red_flags"],
            }
        )
    missing = set(OVERRIDES) - {r["rule_id"] for r in rules}
    if missing:
        raise KeyError(f"OVERRIDES thừa (không có trong Excel): {sorted(missing)}")
    return {**HEADER, "total_rules": len(rules), "rules": rules}


def main():
    if len(sys.argv) < 2:
        print("Usage: python build_urd_rules.py <checklist.xlsx> [output.json]")
        sys.exit(1)
    xlsx = Path(sys.argv[1])
    out = (
        Path(sys.argv[2])
        if len(sys.argv) > 2
        else Path(__file__).with_name("urd_checklist_rules.json")
    )
    data = build(xlsx)
    out.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Saved {out} — {data['total_rules']} rules")


if __name__ == "__main__":
    main()
