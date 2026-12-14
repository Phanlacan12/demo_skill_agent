---
name: phan-loai-van-ban
description: Phân loại văn bản đến (công văn, tờ trình, thông báo...) về đúng đơn vị xử lý. Dùng khi người dùng gửi nội dung/trích yếu văn bản và cần biết chuyển cho phòng ban nào.
license: Nội bộ
compatibility: Cần tool execute để chạy script Python 3.10+ (chỉ dùng thư viện chuẩn).
allowed-tools: read_file execute
metadata:
  version: "3"
  changelog: "Chuẩn hóa văn bản trước khi so từ khóa: Unicode NFC, gộp khoảng trắng (văn bản dán từ PDF), thay từ nội bộ (tên hệ thống, dự án, viết tắt) theo từ điển tu_dien"
---
# Phân loại văn bản đến

## Khi nào dùng
- Người dùng gửi trích yếu hoặc nội dung một văn bản đến và hỏi chuyển cho đơn vị nào.
- Không dùng cho văn bản đi, hoặc khi người dùng hỏi về nội dung nghiệp vụ của văn bản.

## Quy trình
1. Chạy script phân loại bằng tool `execute`. Đường dẫn script là thư mục chứa file SKILL.md này cộng
   `scripts/phan_loai.py` (dùng đường dẫn tuyệt đối như trong danh sách skill):

   ```bash
   python <thư mục skill>/scripts/phan_loai.py --text "<trích yếu văn bản>"
   ```

2. Script in ra đúng một dòng JSON theo `assets/output-schema.json`. Trả về nguyên JSON đó, không thêm chữ nào khác.
3. Nếu script báo lỗi, đọc `references/huong-dan-dinh-tuyen.md` rồi tự phân loại theo bảng trong
   `assets/bang-dinh-tuyen.json`, vẫn trả về đúng định dạng JSON.

## Thành phần của skill
| File | Vai trò |
|---|---|
| `scripts/phan_loai.py` | Điểm vào: nhận `--text`, in JSON kết quả |
| `scripts/chuan_hoa.py` | Chuẩn hóa văn bản: Unicode NFC, chữ thường, gộp khoảng trắng, thay từ nội bộ theo `tu_dien` |
| `assets/bang-dinh-tuyen.json` | Bảng định tuyến (đơn vị, từ khóa, từ điển nội bộ, đơn vị mặc định): sửa file này để đổi cách phân loại |
| `assets/output-schema.json` | JSON Schema của kết quả |
| `references/huong-dan-dinh-tuyen.md` | Chức năng từng đơn vị, quy tắc khi khớp nhiều đơn vị; chỉ đọc khi cần |

## Định dạng đầu ra
Chỉ trả về một JSON, không thêm chữ nào khác:
`{"don_vi": "<tên đơn vị trong bảng>", "ly_do": "<từ khóa đã khớp>"}`
