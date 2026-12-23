# Xác định phiên bản code & chi nhánh triển khai

Nhiều hệ thống lớn giữ song song nhiều bản của cùng một màn hình/mô-đun (ví dụ `foo.js`, `foo_v2.js`, `foo_new.js`...), và cấu hình điều hướng (menu/route) ở mỗi nơi triển khai trỏ tới một bản khác nhau. Đối soát nhầm bản → kết luận Thiếu/Lệch sai. Chạy:

```bash
python SKILL_DIR/scripts/ds.py variants --src ./source --out ket_qua
```

Lệnh ghi `ket_qua/variants.json` và `ket_qua/variants.md`: với mỗi "họ" màn hình, liệt kê các bản, bản nào được chi nhánh (file menu) nào trỏ tới, độ đầy đủ (số symbol/dòng/`?version=`), bản **khuyến nghị để đối soát** (đầy đủ nhất) và bản **mồ côi** (không menu nào trỏ tới → nghi code chết). Chạy sau bước `graph` để có thêm cột số symbol. Khi chấm ở bước 4, ưu tiên bản được khuyến nghị; nếu bản đầy đủ nhất khác bản đang triển khai thì nói rõ trong `note`.

**Cảnh báo mã nhiều phiên bản (quan trọng).** Khi đã có `srs_code.json`, chạy lại `variants` một lần nữa: lệnh sẽ **đối chiếu chéo** dẫn chứng đã chấm với các họ đa phiên bản và thêm mục **"⚠ CẢNH BÁO: yêu cầu đối soát dính mã nhiều phiên bản"** vào cuối `variants.md`, liệt kê mọi yêu cầu có dẫn chứng trỏ vào file thuộc họ nhiều bản — đánh dấu mạnh khi dẫn chứng là **bản MỒ CÔI** (kết luận có thể vô nghĩa vì code không chạy ở đâu) hoặc **không phải bản đầy đủ nhất**. Với mỗi cảnh báo, kiểm lại xem đã chấm đúng bản đang triển khai chưa; nếu chấm nhầm bản mồ côi/bản cũ thì sửa dẫn chứng sang bản đúng rồi chấm lại, và ghi `⚠ mã nhiều phiên bản: ...` vào `note`. Nêu số lượng cảnh báo này khi báo cáo cho người dùng. Ngoài ra, khi chạy `report`, sheet **SRS-Code** có thêm cột **"Code nhiều version" (Có/Không)** — đánh dấu yêu cầu có dẫn chứng trỏ vào file thuộc họ đa phiên bản; muốn xem các bản khác nhau ra sao thì sang tab **"So sánh phiên bản"**.

**So sánh code giữa các phiên bản.** Để biết các bản khác nhau thế nào (tính năng + vấn đề code), chạy:

```bash
python SKILL_DIR/scripts/ds.py compare --src ./source --out ket_qua --only <từ_khóa>        # cơ học (không LLM)
python SKILL_DIR/scripts/ds.py compare --src ./source --out ket_qua --only <từ_khóa> --ocr  # + review bằng OCR + Claude CLI
```

Phần **cơ học** (luôn chạy): với mỗi họ, so bản mốc (bản đang triển khai) với từng bản khác — hàm chỉ có ở mỗi bản, chênh LOC, mã SQL/SP chỉ có ở một bản → suy ra khác biệt tính năng tổng quan. Phần **`--ocr`** (tùy chọn, tốn quota): lấy luật review từ `ocr delegate rule` (OpenCodeReview, không cần API key) rồi để `claude -p` (Claude CLI) đọc diff và tóm tắt khác biệt tính năng + vấn đề code từng bản. (OCR cần git repo; nếu source không phải git, script tự tạo một repo git tạm rồi xoá sau khi dùng — không đụng tới source.) Vì tốn quota, **lọc phạm vi bằng `--only <từ khóa>`** (vd một phân hệ) và/hoặc `--max-families N`. Nếu lần trước có cặp lỗi (vd chạm giới hạn quota), chạy lại với thêm `--resume` để **giữ review cũ còn tốt, chỉ chạy lại cặp thiếu/lỗi**. Kết quả vào `ket_qua/version_compare.json`; bước `report` tự thêm tab **"So sánh phiên bản"** vào Excel.
