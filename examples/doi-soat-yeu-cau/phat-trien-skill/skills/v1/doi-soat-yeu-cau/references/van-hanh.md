# Vận hành: giám sát graph, khối lượng lớn, chạy lại, chạy tự động

## Giám sát phần truy vấn graph

Lệnh `candidates` ghi vết vào `ket_qua/trace.jsonl`: với mỗi yêu cầu SRS là từ khóa đã dùng, từng symbol tìm được kèm điểm và nguồn khớp (`symbol` = tên trong graph, `text` = nội dung file, `neighbor` = quan hệ gọi/chứa trong graph), các khoảng dòng đã đưa ra, và thời gian. Mỗi yêu cầu giữ lần chạy mới nhất.

Sau `verify`, chạy:

```bash
python SKILL_DIR/scripts/ds.py stats --out ket_qua
```

Lệnh so vết truy vấn với dẫn chứng cuối cùng để biết graph có thực sự giúp không. Cùng số liệu này nằm ở sheet "Giám sát" và cuối sheet "Tổng hợp". Cách đọc và việc nên làm:

- **Không có ứng viên** cao (trên ~20%): từ khóa chưa khớp cách đặt tên trong code. Bổ sung bảng thuật ngữ, sửa `keywords`, chạy lại `candidates --ids ...`.
- **Tỷ lệ trúng** thấp (dẫn chứng nằm ngoài ứng viên): graph tìm trượt và bạn phải tự Grep là chính. Xem các yêu cầu bị trượt trong sheet "Giám sát", lấy tên symbol đúng đưa vào `keywords`.
- **Dòng ứng viên thực sự được dẫn chứng** rất thấp: ứng viên nhiều nhiễu; giảm `--top` (mặc định 10) hoặc dùng từ khóa đặc thù hơn thay cho từ chung như `status`, `id`.
- **Nguồn khớp**: nếu hầu hết trúng nhờ `text` mà không nhờ `symbol`/`neighbor`, graph đang đóng góp ít; kiểm tra số symbol mà lệnh `graph` in ra có tương xứng với repo không (ngôn ngữ chưa được graphify hỗ trợ sẽ cho graph rỗng).

Khi báo cáo cho người dùng, nêu tỷ lệ không có ứng viên và tỷ lệ trúng nếu chúng bất thường, vì chúng ảnh hưởng độ tin cậy của các dòng "Thiếu". Muốn soi riêng một node trong graph, dùng `graphify explain "TênSymbol"` hoặc `graphify path "A" "B"`.

## Khi khối lượng lớn

Trên khoảng 40 yêu cầu SRS, hoặc tài liệu dài hơn ~60.000 ký tự, hãy chia việc cho subagent để mỗi phần được đọc kỹ. Nếu tài liệu có phân hệ thì chia theo phân hệ trước (mục 2.5); chỉ chia theo mục lớn khi không tách được phân hệ:

- Tách yêu cầu: mỗi subagent một nhóm mục lớn của tài liệu, trả về mảng mục; bạn gộp lại và đánh `id` liên tục.
- Chấm code: mỗi subagent 8–10 yêu cầu SRS, ghi kết quả vào `ket_qua/parts/srs_code_01.json`, `_02.json`… (cùng định dạng `{"rows": [...]}`). `verify` tự gộp các file trong `parts/`. Tương tự với `parts/urd_srs_*.json`.
- Đưa cho mỗi subagent phần "Nguyên tắc", bảng trạng thái, định dạng JSON, bảng thuật ngữ, và đường dẫn file ứng viên của nó.

## Chạy lại sau khi có thay đổi

- Tài liệu đổi: chạy lại `read`, sửa các mục bị ảnh hưởng trong `urd.json`/`srs.json`, chấm lại các dòng liên quan, rồi `verify` và `report`.
- Code đổi: chạy lại `graph` và `candidates --ids S-012,S-013` cho các yêu cầu liên quan, chấm lại, rồi `verify` và `report`.
- BA/dev sửa tay các file JSON: chỉ cần `verify` rồi `report`.

## Chạy tự động không cần Claude Code

`scripts/doisoat.py` chạy toàn bộ quy trình qua API (cần `pip install anthropic` và `ANTHROPIC_API_KEY`), dùng cho CI hoặc chạy hàng loạt:

```bash
python SKILL_DIR/scripts/doisoat.py --urd URD.docx --srs SRS.docx --src ./source --out ket_qua
```

Chế độ này chỉ chấm trên các đoạn code ứng viên, không lần theo code như bạn làm ở bước 4, nên kém chính xác hơn. Chỉ dùng khi người dùng yêu cầu chạy tự động.
