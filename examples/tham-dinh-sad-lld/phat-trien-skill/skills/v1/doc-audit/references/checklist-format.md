# Checklist thẩm định

Chuẩn thẩm định nằm trong `checklists/*.yaml`, mỗi file cho một loại tài liệu. Agent **không** tự đi tìm "vấn đề":
mỗi tiêu chí trong checklist nhận đúng một kết quả, và code kiểm chứng kết quả đó trước khi đưa vào báo cáo.

| File | Tài liệu | Mức C4 | Mã |
|---|---|---|---|
| `sad.yaml` | SAD | C1 Context, C2 Container, Deployment, xuyên suốt (NFR, HA/DR, bảo mật, vận hành) | `SAD-*` |
| `lld.yaml` | LLD | C3 Component, C4 Code (API, CSDL, resilience, logging, cache) | `LLD-*` |
| `sizing.yaml` | Sizing | Deployment (năng lực, lưu trữ, giả định, môi trường) | `SIZ-*` |
| `cross.yaml` | Nhiều tài liệu | Nhất quán giữa các mức: C1↔LLD, C2↔C3, Deployment↔Sizing, NFR↔Sizing | `XDOC-*` |

Sửa file nào thì `checklist_version` và `prompt_version` đổi theo: chạy lại eval (`python -m src.evaluation.runner`)
và cập nhật `samples/*/expected_results.json` nếu thêm hoặc đổi tiêu chí.

## Trường của một tiêu chí

```yaml
- id: SAD-HA-01                 # duy nhất, tiền tố theo file (SAD-/LLD-/SIZ-/XDOC-)
  c4_level: container           # context | container | component | code | deployment | cross_cutting
  area: HA                      # nhóm hiển thị trong báo cáo
  title: Không có Single Point of Failure
  method: llm                   # llm (mặc định) | section_present | sizing
  requirement: Mọi container stateful ... có từ 2 node trở lên hoặc cơ chế failover.
  look_in: Kiến trúc tổng thể, Kiến trúc triển khai, HA      # gợi ý vị trí cho agent
  pass_when: Mọi thành phần trên được nêu chế độ HA ...       # điều kiện ĐẠT, phải kiểm được từ chữ trong tài liệu
  fail_when: Có thành phần được ghi rõ chạy một node ...      # điều kiện KHÔNG ĐẠT
  na_when: ...                  # tuỳ chọn; không có thì agent không được trả N/A
  keywords: [single node, cluster, sentinel, failover]      # xem mục "keywords"
  severity: high                # critical | high | medium | low: mức độ khi FAIL/MISSING, cố định
  weight: 8                     # tuỳ chọn: trọng số cho điểm tuân thủ; mặc định theo severity (10/5/2/1)
  recommendation: Bổ sung dự phòng ...                      # khuyến nghị in ra khi FAIL/MISSING
```

Trường riêng theo `method`:

| method | Ai kết luận | Trường bắt buộc |
|---|---|---|
| `llm` | Agent của tài liệu, code kiểm chứng | `requirement`, `pass_when`, `fail_when` |
| `section_present` | Code: có section nào có tiêu đề chứa từ khoá không | `section_keywords` (không dấu, lowercase) |
| `sizing` | Code: `src/validators/sizing_calc.py` | `sizing_metric`: `inputs`, `peak_tps`, `cpu_cores`, `cpu_util`, `storage_gb`, `ram_gb`, `overprovision` |
| (cross) | Agent cross-doc | `compare`: các tài liệu phải đối chiếu, VD `[sad, sizing]` |

### Viết `pass_when` / `fail_when` thế nào

Đây là phần quyết định độ chính xác. Điều kiện phải **kiểm được bằng cách đọc chữ trong tài liệu**, không cần suy luận:

- Tốt: "Có cả RTO và RPO, mỗi giá trị có số và đơn vị."
- Không tốt: "RTO/RPO hợp lý." Agent sẽ phải tự định nghĩa "hợp lý", và kết quả khác nhau giữa các lần chạy.
- Một tiêu chí chỉ kiểm một điều. Cần kiểm hai điều khác nhau (VD xác thực và phân quyền) thì tách thành hai tiêu chí.
- Ngưỡng định lượng ghi rõ số (VD "SLA ≥ 99.9%", "> 1 triệu bản ghi/ngày").

### `keywords`

Từ khoá (không dấu, lowercase) mà nếu xuất hiện thì tài liệu **có đề cập** tới nội dung tiêu chí. Code dùng chúng để:

1. Chỉ cho agent các vị trí có nhắc tới (phần "Gợi ý vị trí" trong prompt).
2. **Phản kiểm MISSING:** agent kết luận "tài liệu không đề cập" mà tài liệu lại có từ khoá thì kết quả bị chuyển sang
   NEEDS_REVIEW.

Vì vậy từ khoá phải **đặc trưng cho khái niệm**, không chung chung. VD cho tiêu chí idempotency, dùng `idempoten`,
`dedup` chứ không dùng `consumer`, `kafka`. Từ ≤ 3 ký tự (`rto`, `waf`) được khớp nguyên từ; từ dài hơn khớp chuỗi
con, nên `truc` sẽ khớp cả "kiến trúc".

## Kết quả của một tiêu chí

Mỗi tiêu chí cho ra một `CriterionResult` (`src/schemas/audit.py`):

| Trường | Nguồn | Ý nghĩa |
|---|---|---|
| `status` | agent / code | `PASS`, `FAIL` (có đề cập nhưng sai/thiếu), `MISSING` (không đề cập), `NA`, `NEEDS_REVIEW` |
| `evidence[]` | agent trích, **code kiểm chứng** | `quote` nguyên văn, `location` (section hoặc `Sheet!rowN`) do code tìm, `verified` |
| `observed`, `reason` | agent / code | Tài liệu nói gì; vì sao ra kết luận đó |
| `severity`, `recommendation` | checklist | Cố định theo tiêu chí, agent không chọn |
| `flags` | code | Lý do code hạ kết quả xuống NEEDS_REVIEW |

### Code hạ kết quả xuống NEEDS_REVIEW khi

| Cờ | Điều kiện |
|---|---|
| `evidence_required` | PASS/FAIL không kèm trích dẫn |
| `evidence_unverified` | Không trích dẫn nào khớp nguyên văn tài liệu (agent bịa hoặc diễn giải) |
| `evidence_doc_missing` | Tiêu chí cross thiếu trích dẫn đã kiểm chứng từ một tài liệu trong `compare` |
| `missing_but_keyword_found` | Agent nói MISSING nhưng tài liệu có từ khoá của tiêu chí |
| `na_not_allowed` | Agent trả NA cho tiêu chí không có `na_when` |
| `not_answered` / `agent_error` | Agent bỏ sót tiêu chí / lời gọi LLM lỗi |
| `section_thin` | (code) Section có nhưng gần như trống |

Mã tiêu chí lạ do agent tự thêm bị loại và ghi vào `llm_calls/<agent>.json` (`dropped_criteria`).

### Kết luận (verdict)

- Có tiêu chí **critical** FAIL/MISSING → `FAIL`
- Có tiêu chí **high** FAIL/MISSING, hoặc tiêu chí critical/high đang NEEDS_REVIEW → `PASS_WITH_CONDITIONS`
- Còn lại → `PASS`
