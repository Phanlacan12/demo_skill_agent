---
name: phan-loai-van-ban
description: Phân loại văn bản đến (công văn, tờ trình, thông báo...) về đúng đơn vị xử lý. Dùng khi người dùng gửi nội dung/trích yếu văn bản và cần biết chuyển cho phòng ban nào.
license: Nội bộ
compatibility: Cần tool execute để chạy script Python 3.10+ (chỉ dùng thư viện chuẩn).
allowed-tools: read_file execute
metadata:
  version: "4"
  changelog: "Văn bản không khớp từ khóa: agent đọc tài liệu tham khảo và suy luận đơn vị theo chức năng, thay vì luôn trả Văn phòng (nhóm khong-tu-khoa của goldset)"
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

2. Script in ra đúng một dòng JSON theo `assets/output-schema.json`. Xem trường `ly_do`:
   - **Không** bắt đầu bằng `không khớp`: script đã khớp từ khóa. Trả về nguyên JSON đó, không thêm chữ nào khác.
   - Bắt đầu bằng `không khớp`: script không thấy từ khóa nào nên mới rơi về đơn vị mặc định. **Không trả ngay**,
     làm tiếp bước 3.
3. Đọc `references/huong-dan-dinh-tuyen.md` (mục "Khi script không khớp từ khóa") rồi tự xác định đơn vị phụ trách
   theo **chức năng** của từng đơn vị:
   - `don_vi`: đúng một tên trong cột "Đơn vị" của tài liệu đó, viết y nguyên (kể cả dấu gạch ngang);
   - `ly_do`: `suy luận: <căn cứ ngắn gọn, tối đa 15 từ>`;
   - chỉ chọn `Văn phòng` khi văn bản thuộc chức năng của Văn phòng, hoặc thật sự không thuộc đơn vị nào.
4. Nếu script báo lỗi: làm như bước 3.

## Thành phần của skill
| File | Vai trò |
|---|---|
| `scripts/phan_loai.py` | Điểm vào: nhận `--text`, in JSON kết quả |
| `scripts/chuan_hoa.py` | Chuẩn hóa văn bản: Unicode NFC, chữ thường, gộp khoảng trắng, thay từ nội bộ theo `tu_dien` |
| `assets/bang-dinh-tuyen.json` | Bảng định tuyến (đơn vị, từ khóa, từ điển nội bộ, đơn vị mặc định): sửa file này để đổi cách phân loại |
| `assets/output-schema.json` | JSON Schema của kết quả |
| `references/huong-dan-dinh-tuyen.md` | Chức năng từng đơn vị, quy tắc khi khớp nhiều đơn vị, cách suy luận khi không khớp từ khóa; chỉ đọc khi cần |

## Định dạng đầu ra
Chỉ trả về một JSON, không thêm chữ nào khác (kể cả khi đã suy luận ở bước 3):
`{"don_vi": "<tên đơn vị>", "ly_do": "<từ khóa đã khớp | suy luận: căn cứ>"}`
