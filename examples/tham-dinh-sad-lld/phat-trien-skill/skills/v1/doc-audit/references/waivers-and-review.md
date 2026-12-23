# Dữ liệu theo dự án: duyệt, ngoại lệ và sổ thẩm định

Mỗi dự án có một thư mục `projects/<mã dự án>/`, mã trùng với `--project` khi chạy `src.main`. Thư mục này được
**commit vào git**: lịch sử thay đổi ngoại lệ có thể xem bằng `git log`, và thay đổi được duyệt qua PR.

```
projects/<mã dự án>/
  reviews/<kỳ>.yaml quyết định của người thẩm định cho từng tiêu chí (sửa bằng CLI src.review.cli)
  waivers.yaml      ngoại lệ do hội đồng phê duyệt (sửa bằng CLI src.waivers.cli)
  audit_log.jsonl   mỗi đợt đã CHỐT một dòng, code tự ghi
```

## Ba bước của một đợt thẩm định

| Bước | Ai | Lệnh | Kết quả |
|---|---|---|---|
| 1. Chấm | Agent + code | `python -m src.main --project X --period 2026-H1 ...` | `runs/2026-H1_X/audit_report.{json,md}`: bản agent chấm, chưa có giá trị chính thức |
| 2. Duyệt | Người thẩm định | `python -m src.review.cli todo / decide ...` | `projects/X/reviews/2026-H1.yaml` |
| 3. Chốt | Trưởng hội đồng | `python -m src.review.cli finalize ... --by ...` | `runs/2026-H1_X/final_report.{json,md}` + một dòng `audit_log.jsonl` |

Ngoại lệ (`waivers.yaml`) được ghi giữa bước 2 và bước 3, sau khi hội đồng họp.

## Duyệt: sửa kết luận khác với ngoại lệ

| | Sửa kết luận (`review decide --action override`) | Ngoại lệ (`waivers add`) |
|---|---|---|
| Dùng khi | Agent/code kết luận **sai sự thật** (VD nói MISSING nhưng mục 4.3 có) | Kết luận **đúng**, lỗi có thật, nhưng hội đồng chấp nhận |
| Phạm vi | Một kỳ (`reviews/<kỳ>.yaml`) | Kéo dài tới `expires` |
| Kết quả cuối | Đổi trạng thái; vẫn giữ kết luận gốc của agent (`agent_status`) | Giữ trạng thái FAIL, gắn `disposition` |
| Dùng để | Đo độ chính xác của agent theo từng tiêu chí (`overrides` trong `audit_log.jsonl`) | Theo dõi cam kết khắc phục |

Quy tắc khi ghi quyết định (code kiểm tra):
- `confirm`: đồng ý với kết luận của agent. Không dùng được cho NEEDS_REVIEW, vì "cần xem" chưa phải kết luận.
- `override`: bắt buộc có lý do. Đổi thành PASS/FAIL thì bắt buộc có bằng chứng: `--evidence "tài liệu|vị trí|trích dẫn"`.
  Trích dẫn được kiểm chứng với tài liệu và đánh dấu ✓ nếu khớp. Bằng chứng là hình hay sơ đồ thì chỉ cần vị trí.
- Mỗi quyết định lưu kết luận của agent tại lúc duyệt. Nếu agent chạy lại (VD dự án nộp bản tài liệu mới) và ra kết
  quả khác, quyết định cũ **không được áp** và được báo trong mục "Quyết định bị bỏ qua", để người duyệt duyệt lại.
- **Không chốt được** khi còn tiêu chí critical/high ở trạng thái NEEDS_REVIEW (trừ khi có ngoại lệ `not_applicable`).
  Tiêu chí medium/low còn NEEDS_REVIEW vẫn chốt được và được liệt kê là "còn cần xem".
- Bước chốt yêu cầu bản chấm có LLM (không chốt bản `--no-llm`). Kết quả agent (`audit_report.json`) không bị ghi đè.

## Điểm tuân thủ có trọng số

Báo cáo có thêm điểm = trọng số tiêu chí đạt / trọng số tiêu chí đã kết luận, tính chung, theo tài liệu và theo mức C4,
kèm độ phủ và chênh lệch với kỳ trước. **Điểm không quyết định kết luận**, vì điểm cộng dồn có thể che một lỗi
critical. Kết luận vẫn theo luật chặn của severity.

Trọng số mặc định theo severity: critical 10, high 5, medium 2, low 1. Đặt riêng cho một tiêu chí bằng `weight:` trong
checklist YAML. Đổi trọng số không làm ngoại lệ cũ mất hiệu lực.

`audit_log.jsonl` chỉ chứa trạng thái và metadata, không chứa nội dung tài liệu.

## Ngoại lệ là gì

Checklist là chuẩn chung. Ngoại lệ là quyết định riêng của hội đồng cho **một dự án**, có hai loại:

| type | Dùng khi | Bắt buộc |
|---|---|---|
| `conditional_pass` | Tiêu chí không đạt nhưng được chấp nhận tạm thời, kèm cam kết khắc phục | `conditions`, `expires` |
| `not_applicable` | Tiêu chí không áp dụng cho dự án (VD hệ thống chỉ dùng nội bộ → không cần WAF) | lý do, người duyệt |

`expires` là **kỳ cuối cùng** ngoại lệ còn hiệu lực (gồm cả kỳ đó), VD `2027-H1`.

Ngoại lệ **không được đưa vào prompt**. Agent vẫn chấm theo tài liệu, code áp ngoại lệ sau đó. Nhờ vậy báo cáo
luôn giữ trạng thái gốc (FAIL) và kèm cách xử lý.

## Kỳ sau xử lý thế nào

| Ngoại lệ | Kết quả kỳ này | Báo cáo hiển thị | Ảnh hưởng kết luận |
|---|---|---|---|
| Còn hạn | FAIL / MISSING | 🛡 Điều kiện đang theo dõi | Không chặn; kết luận tối đa là ĐẠT CÓ ĐIỀU KIỆN (kể cả tiêu chí critical) |
| Quá hạn | FAIL / MISSING | ⏰ Ngoại lệ quá hạn | Tính lỗi bình thường |
| Tiêu chí đã đổi nội dung | FAIL / MISSING | ⚠ Cần hội đồng xác nhận lại | Tính lỗi cho tới khi `reconfirm` |
| Còn hạn | PASS | ✔ Đề xuất đóng | Người thẩm định kiểm tra rồi `close` |
| `not_applicable` | FAIL / MISSING / cần xem | 🛡 N/A theo quyết định | Không tính lỗi |
| Bất kỳ | NEEDS_REVIEW | Hiện kèm ngoại lệ | Giữ nguyên "cần xem" |

Ngoài ra, nếu có đợt đã chốt trước đó, báo cáo so với đợt gần nhất ở **kỳ trước** và liệt kê:
- **Hồi quy**: kỳ trước đạt, kỳ này không đạt.
- **Đã khắc phục**: kỳ trước không đạt, kỳ này đạt.

"Tiêu chí đã đổi nội dung" được phát hiện qua hash các trường quyết định PASS/FAIL của tiêu chí (`requirement`,
`pass_when`, `fail_when`, `severity`…). Sửa `keywords` hay `recommendation` không làm ngoại lệ mất hiệu lực.

## Quy trình

```bash
# 1. Chấm, duyệt, chốt
python -m src.main --project ProjectX --period 2026-H1 --sad ... --lld ... --sizing ...
python -m src.review.cli todo   --project ProjectX --period 2026-H1
python -m src.review.cli decide --project ProjectX --period 2026-H1 --criterion SAD-HA-04 --action override \
    --status PASS --reason "Mục 4.3 có liveness/readiness và HPA" --by "Nguyễn A" \
    --evidence "sad|4.3 Vận hành trên Kubernetes|Mỗi service cấu hình liveness/readiness probe"
python -m src.review.cli finalize --project ProjectX --period 2026-H1 --by "Trưởng hội đồng"

# 2. Hội đồng họp, chấp nhận một số tiêu chí không đạt
python -m src.waivers.cli add --project ProjectX --criterion SAD-HA-02 --period 2026-H1 --expires 2027-H1 \
    --reason "Ngân sách 2026 chưa có DC2; rủi ro chấp nhận vì có backup hằng ngày" \
    --condition "Triển khai DC2 trước kỳ 2027-H1" --condition "Diễn tập khôi phục từ backup quý 4/2026" \
    --approved-by "Hội đồng kiến trúc – biên bản 12/2026"

python -m src.waivers.cli add --project ProjectX --criterion SAD-SEC-05 --type not_applicable --period 2026-H1 \
    --reason "Hệ thống chỉ phục vụ nội bộ, không public Internet" --approved-by "Hội đồng kiến trúc"

# 3. Commit projects/ProjectX/ (PR để người khác duyệt)

# 4. Kỳ sau: chấm -> duyệt -> chốt lại, xem mục "Ngoại lệ và theo dõi giữa các kỳ" trong final_report.md
python -m src.waivers.cli list --project ProjectX --period 2026-H2     # tình trạng từng ngoại lệ ở kỳ này

# 5. Xử lý theo báo cáo
python -m src.waivers.cli close     --project ProjectX --id W-2026H1-001 --period 2027-H1 --by "..." --note "Đã có DC2"
python -m src.waivers.cli extend    --project ProjectX --id W-2026H1-001 --expires 2027-H2 --period 2027-H1 --by "..." --note "Lý do gia hạn"
python -m src.waivers.cli reconfirm --project ProjectX --id W-2026H1-001 --period 2026-H2 --by "..." --note "Tiêu chí mới vẫn áp dụng ngoại lệ"
python -m src.waivers.cli revoke    --project ProjectX --id W-2026H1-001 --period 2026-H2 --by "..." --note "Lý do thu hồi"
```

Mỗi lệnh ghi thêm một sự kiện vào `history` của ngoại lệ (ai, kỳ nào, ghi chú, lúc nào). Ngoại lệ đã đóng hoặc
thu hồi vẫn được giữ trong file. Mỗi tiêu chí chỉ được có một ngoại lệ `active` tại một thời điểm. Báo cáo hiển
thị số lần gia hạn để hội đồng thấy các cam kết bị dời nhiều lần.

Có thể sửa `waivers.yaml` bằng tay, nhưng code sẽ kiểm tra hợp lệ khi chạy. Ngoại lệ thiếu hạn, thiếu điều kiện,
trùng mã hoặc trùng tiêu chí sẽ làm lần thẩm định dừng với thông báo lỗi.
