# Hướng dẫn định tuyến văn bản đến

Tài liệu tham khảo cho agent khi script không chạy được, không khớp từ khóa, hoặc kết quả cần giải thích thêm.

## Chức năng các đơn vị
| Đơn vị | Phụ trách |
|---|---|
| Phòng Tài chính - Kế toán | Mọi việc liên quan tới tiền: kinh phí, thanh toán, chuyển khoản, hóa đơn, tạm ứng, quyết toán, ngân sách, công nợ, thuế |
| Phòng Tổ chức - Nhân sự | Mọi việc liên quan tới con người: tuyển dụng, bổ nhiệm, hợp đồng lao động, chế độ, nghỉ phép, đào tạo và bồi dưỡng cán bộ, thi đua khen thưởng, kỷ luật |
| Phòng Kỹ thuật - CNTT | Hạ tầng và phần mềm: sự cố, hệ thống, mạng, máy chủ, phần mềm, cổng thông tin, tài khoản và đăng nhập, thiết bị CNTT, an toàn thông tin |
| Văn phòng | Hành chính chung: hội nghị, lịch công tác, văn thư, con dấu, phát hành văn bản, lễ tân; đơn vị mặc định khi không xác định được |

## Quy tắc của script (khớp từ khóa)
1. Chuẩn hóa văn bản trước khi so: Unicode NFC, chữ thường, gộp nhiều khoảng trắng thành một
   (văn bản dán từ PDF hay thừa khoảng trắng), thay từ nội bộ của đơn vị (tên hệ thống, dự án,
   viết tắt) bằng từ chuẩn theo `tu_dien` trong `assets/bang-dinh-tuyen.json`
   (vd "Sen Vàng" là phần mềm quản lý nội bộ -> "phần mềm").
2. Chọn đơn vị có **nhiều từ khóa khớp nhất**.
3. Hai đơn vị khớp bằng nhau: chọn đơn vị đứng trước trong `assets/bang-dinh-tuyen.json`.
4. Không khớp từ khóa nào: script trả đơn vị mặc định (`mac_dinh`), `ly_do` ghi "không khớp, dùng mặc định".

## Khi script không khớp từ khóa
Bảng từ khóa không bao giờ đủ: văn bản thật dùng nhiều cách diễn đạt khác nhau cho cùng một việc. Khi script trả
"không khớp", đọc trích yếu và tự hỏi: **văn bản này đề nghị / báo cáo việc gì, việc đó thuộc chức năng của đơn
vị nào** trong bảng trên.

- Việc về tiền (trả, thu, chuyển khoản, hóa đơn) → Phòng Tài chính - Kế toán.
- Việc về con người (hợp đồng, chế độ, cử đi học, bồi dưỡng) → Phòng Tổ chức - Nhân sự.
- Việc về máy móc, mạng, phần mềm, tài khoản đăng nhập → Phòng Kỹ thuật - CNTT.
- Việc hành chính chung, hoặc không thuộc đơn vị nào ở trên → Văn phòng.

Ghi `ly_do` dạng `suy luận: <căn cứ>` để người đọc biết kết quả không đến từ bảng từ khóa.
