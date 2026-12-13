# Chia theo phân hệ

Sau bước 2, chạy:

```bash
python SKILL_DIR/scripts/ds.py modules --out ket_qua
```

Lệnh in số URD/SRS của từng phân hệ, số SRS thiếu từ khóa, và kích thước tài liệu. Chia theo phân hệ khi tài liệu dài hơn ~60.000 ký tự, hoặc trên ~40 yêu cầu SRS, hoặc khi có nhiều phân hệ mà đọc một lượt sẽ loãng. Nếu chỉ có một phân hệ và tài liệu dài, chia theo mục lớn như mục "Khi khối lượng lớn" bên dưới.

Cách làm khi chia:

- **Bước 3 (URD ↔ SRS)**: mỗi lượt là các tính năng URD của một phân hệ cùng toàn bộ SRS của phân hệ đó. Ghi `ket_qua/parts/urd_srs_01.json`, `_02.json`…
- **Bước 4 (SRS ↔ Code)**: chạy `candidates` theo phân hệ, rồi chấm các yêu cầu của phân hệ đó:

  ```bash
  python SKILL_DIR/scripts/ds.py candidates --module "Hồ sơ" --out ket_qua
  ```

  Ghi kết quả vào `ket_qua/parts/srs_code_01.json`, `_02.json`… (đặt tên theo số thứ tự như trên, không đặt theo tên phân hệ có dấu cách). Graph code vẫn dựng một lần cho cả source; chỉ phần ứng viên và chấm là chia theo phân hệ.
- Nhiều phân hệ có thể giao cho các subagent song song, mỗi subagent một phân hệ (hoặc một nhóm nhỏ nếu phân hệ vẫn lớn). Đưa cho mỗi subagent phần "Nguyên tắc", bảng trạng thái, định dạng JSON, và danh sách mã/đường dẫn ứng viên của phân hệ đó.
- `verify` và `report` tự gộp mọi file trong `parts/`, nên không cần ghép tay.
