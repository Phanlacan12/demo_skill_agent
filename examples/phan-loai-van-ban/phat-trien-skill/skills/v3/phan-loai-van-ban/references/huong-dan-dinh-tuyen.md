# Hướng dẫn định tuyến văn bản đến

Tài liệu tham khảo cho agent khi script không chạy được hoặc kết quả cần giải thích thêm.

## Chức năng các đơn vị
| Đơn vị | Phụ trách |
|---|---|
| Phòng Tài chính - Kế toán | Kinh phí, thanh toán, tạm ứng, quyết toán, ngân sách |
| Phòng Tổ chức - Nhân sự | Tuyển dụng, bổ nhiệm, nghỉ phép, đào tạo, thi đua khen thưởng |
| Phòng Kỹ thuật - CNTT | Sự cố và vận hành hệ thống, mạng, máy chủ, phần mềm, an toàn thông tin |
| Văn phòng | Hội nghị, lịch công tác, văn thư; đơn vị mặc định khi không xác định được |

## Quy tắc
1. Chuẩn hóa văn bản trước khi so: Unicode NFC, chữ thường, gộp nhiều khoảng trắng thành một
   (văn bản dán từ PDF hay thừa khoảng trắng), thay từ nội bộ của đơn vị (tên hệ thống, dự án,
   viết tắt) bằng từ chuẩn theo `tu_dien` trong `assets/bang-dinh-tuyen.json`
   (vd "Sen Vàng" là phần mềm quản lý nội bộ -> "phần mềm").
2. Chọn đơn vị có **nhiều từ khóa khớp nhất**.
3. Hai đơn vị khớp bằng nhau: chọn đơn vị đứng trước trong `assets/bang-dinh-tuyen.json`.
4. Không khớp từ khóa nào: chọn đơn vị mặc định (`mac_dinh`), `ly_do` ghi "không khớp, dùng mặc định".
