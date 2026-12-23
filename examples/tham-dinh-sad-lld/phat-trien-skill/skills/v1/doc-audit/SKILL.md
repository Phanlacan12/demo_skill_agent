---
name: doc-audit
description: >-
  Thẩm định bộ tài liệu dự án gồm SAD (kiến trúc giải pháp), LLD (thiết kế chi tiết) và Sizing (hạ tầng) theo
  checklist mô hình C4 gồm 96 tiêu chí. Kết quả: kết luận từng tiêu chí kèm trích dẫn nguyên văn đã được code kiểm chứng,
  kết luận chung PASS / PASS_WITH_CONDITIONS / FAIL và báo cáo Markdown. Dùng khi người dùng muốn thẩm định, rà soát,
  review hay chấm điểm tài liệu SAD, LLD, sizing, tài liệu kiến trúc hoặc thiết kế (.docx/.pdf/.md, sizing .xlsx/.docx),
  hoặc kiểm tra một bộ hồ sơ trước khi trình hội đồng kiến trúc.
---

# Thẩm định SAD / LLD / Sizing theo checklist C4

Agent chấm từng tiêu chí trong checklist (`assets/checklists/*.yaml`). Nó không đi tìm vấn đề tự do. Mỗi tiêu chí
nhận đúng một kết quả: `PASS`, `FAIL`, `MISSING`, `NA` hoặc `NEEDS_REVIEW`. Code kiểm chứng trích dẫn với nguyên văn
tài liệu, và hạ kết quả xuống `NEEDS_REVIEW` khi không kiểm chứng được. Section bắt buộc và số liệu sizing do code
kết luận, không do LLM.

| Tài liệu | Số tiêu chí | Mức C4 |
|---|---:|---|
| SAD | 44 | C1 Context, C2 Container, Deployment, xuyên suốt (NFR, HA/DR, bảo mật, vận hành) |
| LLD | 32 | C3 Component, C4 Code (API, CSDL, resilience, logging, cache) |
| Sizing | 13 | Deployment (năng lực, lưu trữ, giả định, môi trường) |
| Đối chiếu liên tài liệu | 7 | C1↔LLD, C2↔C3, Deployment↔Sizing, NFR↔Sizing |

## Agent card

Khai báo card theo hợp đồng `agent-a2a/v1` 1.10.0 nằm ở [a2a/agent-card.yaml](a2a/agent-card.yaml) (skillops đọc file
này khi register / deploy). Khe đầu ra: `result` (kết luận từng tiêu chí), `artifact-1` (báo cáo Markdown),
`artifact-2` (AuditReport JSON đầy đủ).

Chạy thành service A2A: `scripts/doc_audit_agent.py` (`DocAuditAgent`), xem `examples/tham-dinh-sad-lld/README.md`.

## Input

Người dùng phải đưa **đủ** đầu vào ngay trong yêu cầu. Agent không hỏi lại, không đoán: thiếu hoặc sai thì từ chối
một lần, kèm danh sách mọi chỗ thiếu / sai và mẫu yêu cầu bên dưới (xem bước 1 của Cách chạy).

| Key (card) | Tham số `run_audit.py` | Bắt buộc | Định dạng | Ghi chú |
|---|---|---|---|---|
| `sad` | `--sad` | **có** | .docx / .pdf / .md, ≤ 50 MB | Tài liệu kiến trúc giải pháp: đối tượng thẩm định chính (ô `subject` của card) |
| `lld` | `--lld` | nên có | .docx / .pdf / .md, ≤ 50 MB | Tài liệu thiết kế chi tiết; thiếu thì tiêu chí LLD và đối chiếu với LLD là Chưa xét |
| `sizing` | `--sizing` | nên có | .xlsx / .docx, ≤ 50 MB | Tham số sizing được bóc tách từ bảng; thiếu thì tiêu chí Sizing là Chưa xét |
| `waivers` | `--waivers` | không | .yaml | Ngoại lệ đã duyệt; `project_id` trong tệp phải trùng `ma-du-an`. Không dùng cùng `--projects-dir` |
| `ma-du-an` | `--ma-du-an` / `--project` | **có** | chữ, số, `.`, `_`, `-` | VD `GenSlide`. Không lấy từ tên thư mục |
| `ky` | `--ky` / `--period` | không | `YYYY-H1` / `YYYY-H2` | Không ghi thì dùng nửa năm hiện tại (không hỏi) |
| (cách gọi AI) | `--provider` hoặc `--khong-llm` | **có** | `anthropic_api` \| `claude_cli` \| `khong-llm` | Người dùng tự chọn; chọn `anthropic_api` / `claude_cli` nghĩa là đồng ý gửi tài liệu tới nhà cung cấp AI. Khoá API **chỉ** đọc từ biến môi trường `ANTHROPIC_API_KEY` |
| | `--model`, `--base-url`, `--effort` | không | | Mặc định `claude-sonnet-5-5` |
| | `--output-dir` | không | thư mục | Không ghi thì dùng `out/<ma-du-an>-<ky>` |

Mẫu yêu cầu đủ (người dùng điền rồi gửi một lần):

```text
Thẩm định SAD / LLD / Sizing
- sad: <đường dẫn .docx/.pdf/.md> (bắt buộc)
- lld: <đường dẫn .docx/.pdf/.md, hoặc "không có">
- sizing: <đường dẫn .xlsx/.docx, hoặc "không có">
- waivers: <đường dẫn .yaml, hoặc "không có">
- ma-du-an: <VD GenSlide>
- ky: <YYYY-H1 | YYYY-H2, bỏ trống = kỳ hiện tại>
- ai: <anthropic_api | claude_cli | khong-llm>
```

## Output

| Slot (card) | File trong `--output-dir` | Media type | Nội dung |
|---|---|---|---|
| `result` | `result.json` | application/json | `AuditReport`: `verdict`, `summary`, `results[]` (mỗi tiêu chí: `status`, `severity`, `c4_level`, `observed`, `reason`, `evidence[]` có `verified`, `recommendation`, `flags`), `sizing`, `score`, `follow_up`, `input_warnings`, `input_notes`, `llm_usage` |
| `artifact-1` | `bao-cao-tham-dinh.md` | text/markdown | Báo cáo: kết luận, tóm tắt điều hành, bảng theo tài liệu và mức C4, tiêu chí không đạt kèm bằng chứng, cần xem, checklist chi tiết |
| (manifest) | `outputs.json` + dòng JSON cuối trên stdout | application/json | `status`, `verdict`, `counts`, `defects_by_severity`, `llm.failed_calls`, đường dẫn từng slot, `warnings` |

Schema đầy đủ, ý nghĩa các cờ và luật kết luận: [references/output-schema.md](references/output-schema.md).

`work/` chứa `parsed_input.json`, `prompt_manifest.json` và `llm_calls/`, trong đó có **nguyên văn tài liệu**. Không
trả thư mục này ra ngoài và không commit nó.

## Cách chạy

1. **Kiểm đầu vào, không hỏi lại.** Đối chiếu yêu cầu với bảng Input. Kiểm hết rồi mới kết luận, không dừng ở lỗi
   đầu tiên:
   - có `sad`; mỗi tệp đã nêu (`sad`, `lld`, `sizing`) tồn tại, đúng định dạng của ô đó, ≤ 50 MB;
   - `waivers` (nếu có) tồn tại, là .yaml, `project_id` trong tệp trùng `ma-du-an`;
   - có `ma-du-an`, chỉ gồm chữ, số, `.`, `_`, `-`;
   - `ky` (nếu có) đúng dạng `YYYY-H1` / `YYYY-H2`;
   - có cách gọi AI: `anthropic_api`, `claude_cli` hoặc `khong-llm`.

   Đủ và đúng hết: chạy luôn, không xác nhận lại. Thiếu hoặc sai bất kỳ mục nào: **không chạy, không đoán** (không lấy
   mã dự án từ tên thư mục, không tự chọn cách gọi AI, không tìm tệp thay thế). Trả lời đúng một lần: liệt kê mọi
   mục thiếu / sai kèm lý do, rồi chép mẫu yêu cầu ở mục Input để người dùng điền đủ và gửi lại. Không đặt câu hỏi
   từng mục.

2. **Cài môi trường** (một lần, Python ≥ 3.11):

   ```bash
   python -m venv .venv
   .venv/bin/python -m pip install -r <skill>/scripts/requirements.txt    # Windows: .venv\Scripts\python
   ```

   Trên Windows, nếu import báo `DLL load failed ... Application Control policy has blocked this file`, xem
   [references/troubleshooting.md](references/troubleshooting.md).

3. **Gọi AI theo đúng lựa chọn của người dùng** (mục `ai` của yêu cầu), không tự đổi:
   - `anthropic_api`: `--provider anthropic_api`, cần biến môi trường `ANTHROPIC_API_KEY`. Đây là cách dùng cho thẩm
     định chính thức, và là cách duy nhất đọc được sơ đồ (hình).
   - `claude_cli`: `--provider claude_cli`, cần `claude auth status` báo đã đăng nhập; đặt `CLAUDE_CLI_PATH` nếu
     `claude` không có trong PATH. Chỉ dùng khi người dùng tự chạy cho mình. Hình không được đọc. Đọc
     [references/claude-cli-subscription.md](references/claude-cli-subscription.md).
   - `khong-llm`: `--khong-llm`, không gửi tài liệu đi đâu; chỉ 19/96 tiêu chí được chấm.

   Lựa chọn `anthropic_api` / `claude_cli` là người dùng đã đồng ý gửi tài liệu tới nhà cung cấp AI: không hỏi lại.
   Điều kiện của lựa chọn không đạt (thiếu `ANTHROPIC_API_KEY`, `claude` chưa đăng nhập): không chạy, không tự chuyển
   sang cách khác; báo lý do và các lựa chọn dùng được trên máy, giống bước 1.

4. **Chạy.** Với tài liệu dài, lệnh có thể mất vài phút, nên chạy nền:

   ```bash
   .venv/bin/python <skill>/scripts/run_audit.py --ma-du-an GenSlide --ky 2026-H2 \
       --sad sad.docx --lld lld.docx --sizing sizing.docx \
       --provider anthropic_api --model claude-sonnet-5-5 --output-dir out/GenSlide-2026-H2
   ```

   Nếu chạm hạn mức, chạy lại đúng lệnh đó với cùng `--output-dir`: tiêu chí đã chấm được lấy lại từ cache
   (`out/.../.cache`).

5. **Kiểm tra lần chạy** qua `outputs.json`:
   - `llm.failed_calls > 0`: có lời gọi lỗi, xem lý do ở cờ `agent_error` trong `result.json`.
   - `warnings` có nội dung: file vượt `maxBytes` của slot.
   - `input_warnings` / `input_notes` trong `result.json`: parse thiếu, hình chưa đọc.

   Nếu lỗi do môi trường (encoding, CLI, DLL), sửa rồi chạy lại trước khi báo kết quả.

6. **Báo cho người dùng**, ngắn gọn:
   - Kết luận và số tiêu chí theo trạng thái, theo từng tài liệu.
   - Các lỗi critical/high kèm mã tiêu chí.
   - Các tiêu chí `NEEDS_REVIEW` mức critical/high.
   - Những điểm làm kết quả kém tin cậy: hình chưa đọc, `SIZ-IN-01` thiếu tham số do file sizing không theo mô hình
     DAU/TPS, tài liệu tham chiếu sang tài liệu khác (lỗi có thể nằm ngoài phạm vi tài liệu).
   - Đường dẫn `bao-cao-tham-dinh.md`.

   Không sửa `result.json` hay báo cáo bằng tay. Nếu bạn thấy một kết luận của agent sai, nói riêng trong câu trả lời
   và chỉ ra bằng chứng.

7. **Bước tiếp theo** (người thẩm định làm, không tự làm khi chưa được yêu cầu): duyệt và chốt bằng
   `python -m src.review.cli` chạy từ thư mục `scripts/`, với `--projects-dir` trỏ tới dữ liệu dự án. Ghi ngoại lệ bằng
   `python -m src.waivers.cli`. Xem [references/waivers-and-review.md](references/waivers-and-review.md).

## Cấu trúc skill

```
SKILL.md                      card, input/output, hướng dẫn
scripts/
  run_audit.py                entrypoint: input theo card -> output slot
  requirements.txt            phụ thuộc Python
  VERSION                     phiên bản + commit của repo nguồn (ghi vào code_version)
  src/                        pipeline: parsers, checklist, agents (LangGraph), reporters, waivers, review
references/
  output-schema.md            schema result.json, cờ, luật kết luận
  pipeline-and-config.md      kiến trúc pipeline, provider, tài liệu dài, đọc hình, chi phí
  claude-cli-subscription.md  chạy bằng gói Claude Pro/Max và giới hạn
  checklist-format.md         định dạng tiêu chí trong checklist YAML
  waivers-and-review.md       ngoại lệ, duyệt, chốt, theo dõi giữa các kỳ
  troubleshooting.md          lỗi thường gặp (Windows, CLI, sizing)
assets/
  checklists/*.yaml           bộ tiêu chí c4-arch-checklist-96
  waivers.example.yaml        mẫu ngoại lệ hợp lệ
  env.example                 mẫu biến môi trường (chép thành scripts/.env)
```

Sửa checklist trong `assets/checklists/` thì `checklist_version` đổi theo. Muốn sửa có đo lường (eval), hãy sửa
trong repo nguồn `agent-document-review` rồi đóng gói lại.
