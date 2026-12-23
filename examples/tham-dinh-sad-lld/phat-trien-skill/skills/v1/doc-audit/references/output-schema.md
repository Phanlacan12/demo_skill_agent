# Kết quả: `result.json` và báo cáo

`scripts/run_audit.py` ghi ba file vào `--output-dir`:

| File | Slot của card | Nội dung |
|---|---|---|
| `result.json` | `result` | `AuditReport` (`scripts/src/schemas/audit.py`), JSON UTF-8 |
| `bao-cao-tham-dinh.md` | `artifact-1` | Cùng nội dung ở dạng đọc được: kết luận, bảng tổng hợp, tiêu chí không đạt, cần xem, checklist chi tiết |
| `outputs.json` | (không) | Manifest của lần chạy, cũng in ra stdout ở dòng cuối |

`work/<kỳ>_<dự án>/` giữ `parsed_input.json` (cây section, tham số sizing), `prompt_manifest.json` (nguyên văn prompt,
hash) và `llm_calls/` (prompt đã ghép, phản hồi thô). Hai thứ sau **chứa nguyên văn tài liệu**: không trả ra ngoài,
không commit.

## `outputs.json`

```json
{
  "status": "completed",
  "run_id": "2026-H2_GenSlide",
  "verdict": "FAIL",
  "counts": {"PASS": 40, "FAIL": 29, "MISSING": 13, "NA": 0, "NEEDS_REVIEW": 14},
  "defects_by_severity": {"critical": 1, "high": 15, "medium": 22, "low": 4},
  "not_assessed": 0,
  "llm": {"used": true, "calls": 7, "failed_calls": 0},
  "outputs": {"result": ".../result.json", "artifact-1": ".../bao-cao-tham-dinh.md"},
  "work_dir": ".../work/2026-H2_GenSlide",
  "warnings": []
}
```

Lỗi đầu vào (mã dự án, kỳ, `waivers.yaml` không hợp lệ): `{"status": "failed", "error": "..."}`, exit code 2.
Lỗi tham số dòng lệnh (thiếu file, sai định dạng): argparse in lỗi ra stderr, exit code 2.
`llm.failed_calls > 0`: lời gọi LLM lỗi không làm dừng chương trình, các tiêu chí liên quan thành `NEEDS_REVIEW`
với cờ `agent_error`.

## `result.json` (`AuditReport`)

| Trường | Kiểu | Ý nghĩa |
|---|---|---|
| `run_id`, `project_name`, `period` | string | `<kỳ>_<dự án>`, mã dự án, kỳ `YYYY-H1/H2` |
| `generated_at` | datetime | Thời điểm tạo |
| `model` | string | `<provider>:<model>` |
| `prompt_version`, `checklist_version`, `code_version` | string | Hash prompt + checklist, hash checklist, phiên bản code (`scripts/VERSION`) |
| `agent_prompt_hashes` | object | Hash prompt thực tế từng agent |
| `llm_usage` | object | `calls`, `failed_calls`, `input_tokens`, `output_tokens`, `cache_read_tokens`, `cache_creation_tokens`, `total_latency_s` |
| `input_files` | object | `sad`/`lld`/`sizing` → đường dẫn |
| `input_warnings` | object | Tài liệu → vấn đề làm thiếu nội dung (parse < 98%, bị cắt). MISSING trên tài liệu đó đã thành NEEDS_REVIEW |
| `input_notes` | object | Thông tin thêm: số hình chưa đọc và lý do, mục lục bị bỏ |
| `reused_results` | string[] | Tiêu chí dùng lại câu trả lời LLM đã cache |
| `verdict` | `PASS` \| `PASS_WITH_CONDITIONS` \| `FAIL` | Kết luận chung, xem luật bên dưới |
| `summary` | string | Tóm tắt điều hành |
| `results` | `CriterionResult[]` | Một phần tử cho mỗi tiêu chí đã đánh giá |
| `not_assessed` | string[] | Mã tiêu chí chưa đánh giá (`--no-llm`, thiếu tài liệu tương ứng) |
| `sizing` | object | `inputs`, `missing_inputs`, `computed`, `checks[]` (metric, declared, computed, deviation, status, formula) |
| `follow_up` | object | `previous_period`, `waivers[]` (ngoại lệ được xét kỳ này), `regressions[]`, `fixed[]` |
| `score` | object | Điểm tuân thủ có trọng số: `overall`, `by_document`, `by_c4` (mỗi mục: `score`, `coverage`, trọng số) |
| `official` | bool | `false` với bản agent chấm; `true` chỉ sau bước chốt (`src.review.cli finalize`) |
| `review` | object \| null | Kết quả duyệt của người thẩm định (chỉ có sau finalize) |

### `CriterionResult`

| Trường | Kiểu | Ý nghĩa |
|---|---|---|
| `criterion_id` | string | VD `SAD-HA-01`, `LLD-API-07`, `SIZ-IN-01`, `XDOC-DEP-01` |
| `document` | `sad` \| `lld` \| `sizing` \| `cross` | Tài liệu của tiêu chí |
| `c4_level` | `context` \| `container` \| `component` \| `code` \| `deployment` \| `cross_cutting` | Mức C4 |
| `area`, `title` | string | Nhóm và tên tiêu chí |
| `severity` | `critical` \| `high` \| `medium` \| `low` | Mức độ khi không đạt (cố định trong checklist) |
| `method` | `deterministic` \| `llm` | Ai kết luận |
| `status` | `PASS` \| `FAIL` \| `MISSING` \| `NA` \| `NEEDS_REVIEW` | Kết luận |
| `observed` | string | Tài liệu thực sự nói gì |
| `reason` | string | Đối chiếu với `pass_when`/`fail_when` |
| `evidence[]` | object[] | `document`, `location` (đường dẫn section hoặc `table#n!rowN`), `quote` (nguyên văn), `verified` (code tìm thấy quote trong tài liệu) |
| `recommendation` | string \| null | Khuyến nghị cố định từ checklist khi FAIL/MISSING |
| `flags` | string[] | Xem bảng cờ |
| `disposition`, `waiver_id` | string \| null | Cách xử lý theo ngoại lệ: `waived`, `na_by_decision`, `waiver_expired`, `waiver_stale`, `resolved` |
| `previous_status` | string \| null | Trạng thái ở kỳ chính thức trước |
| `weight` | number | Trọng số điểm tuân thủ |
| `agent_status`, `review_action`, `reviewed_by`, `review_note` | | Chỉ có sau bước duyệt |

### Cờ (`flags`)

| Cờ | Nghĩa |
|---|---|
| `evidence_unverified` | Trích dẫn của LLM không khớp nguyên văn tài liệu → NEEDS_REVIEW |
| `evidence_required` | PASS/FAIL nhưng không có trích dẫn → NEEDS_REVIEW |
| `evidence_doc_missing` | Tiêu chí đối chiếu thiếu bằng chứng từ một tài liệu |
| `missing_but_keyword_found` | LLM nói MISSING nhưng tài liệu có từ khoá liên quan → NEEDS_REVIEW |
| `not_answered` | LLM không trả kết quả cho tiêu chí |
| `agent_error` | Lời gọi LLM lỗi |
| `section_thin` | Section có nhưng gần như trống |
| `llm_skipped` | Chạy `--no-llm` |
| `evidence_from_figure` | Bằng chứng lấy từ mô tả hình do máy đọc: đối chiếu hình gốc |
| `input_incomplete` | MISSING nhưng tài liệu đọc không đủ |

### Luật kết luận (`verdict`)

Chỉ tính lỗi còn hiệu lực (FAIL/MISSING không được ngoại lệ miễn):

1. Có tiêu chí **critical** FAIL/MISSING → `FAIL`.
2. Có tiêu chí **high** FAIL/MISSING, hoặc tiêu chí critical/high đang `NEEDS_REVIEW`, hoặc có lỗi đang được miễn có
   điều kiện → `PASS_WITH_CONDITIONS`.
3. Còn lại → `PASS`.

Điểm tuân thủ (`score`) chỉ để theo dõi xu hướng, không quyết định kết luận.
