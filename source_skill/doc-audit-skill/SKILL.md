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

```yaml
# Phần khai báo card của agent thẩm định SAD / LLD / Sizing (hợp đồng agent-a2a/v1 1.10.0).
# Đủ trường như template_a2a/agent-urd-sample/agent-card.yaml, trừ ô input `repo` (agent không nhận mã nguồn).
# Định danh (version, agentCode, agentVersion) ghi ở đây phải khớp nhau và khớp scripts/VERSION;
# lúc deploy, giá trị của file project được dùng.
# Đổi khai báo thì tăng agentVersion ở mọi nơi, BE đọc lại card.
# Lúc chạy skillops chỉ điền supportedInterfaces[].url và khoá công khai (keyId, publicKeyJwk).
name: Thẩm định SAD / LLD / Sizing theo checklist C4 96 tiêu chí
description: >-
  Thẩm định bộ tài liệu kiến trúc giải pháp (SAD), thiết kế chi tiết (LLD) và sizing hạ tầng theo checklist mô hình
  C4 (96 tiêu chí: SAD 44, LLD 32, Sizing 13, đối chiếu liên tài liệu 7); trả kết luận từng tiêu chí kèm trích dẫn đã
  kiểm chứng và báo cáo Markdown. Nhận một, hai hoặc cả ba tài liệu: tiêu chí của tài liệu không nộp được trả về là
  chưa đánh giá, tiêu chí đối chiếu cần đủ các tài liệu liên quan. Không nhận mã nguồn.
version: 0.1.0
supportedInterfaces:
  - {url: "", protocolBinding: JSONRPC}        # điền lúc chạy: địa chỉ của agent trên gateway
securitySchemes:
  arKey: {apiKeySecurityScheme: {location: header, name: X-API-Key}}
security: [{arKey: []}]
defaultInputModes: [application/json]
defaultOutputModes: [application/json]
skills:
  - id: score
    name: Thẩm định SAD / LLD / Sizing
    description: Chấm SAD, LLD, Sizing theo checklist C4 96 tiêu chí, đối chiếu giữa các tài liệu
    tags: [review, sad, lld, sizing, c4, checklist]
capabilities:
  streaming: false
  pushNotifications: true
  extensions:
    - uri: urn:agent-review:review:v1
      required: true
      params:
        apiVersion: v1
        agentCode: doc-audit
        agentVersion: 0.1.0
        providerFeatures: [structured_output]   # đọc sơ đồ cần thêm vision (chỉ anthropic_api); thiếu thì hình không được đọc
        llmAccess:
          modes: [direct]
          direct:
            providerTypes: [anthropic_api, claude_cli]   # pipeline có hỗ trợ openai_api nhưng chưa eval
            needs: [apiKey, model, baseUrl]
            credentialEncryption: {alg: RSA-OAEP-256+A256GCM}
        operations:
          - name: score
            outputSlots:
              - {name: result, maxBytes: 4194304, mediaType: application/json, required: true,
                 label: Kết luận theo tiêu chí, display: table}
              - {name: artifact-1, maxBytes: 2097152, mediaType: text/markdown, required: false,
                 label: Báo cáo thẩm định SAD / LLD / Sizing, display: markdown, fileName: bao-cao-tham-dinh.md}
        limits: {maxActiveTasks: 2, maxRequestBytes: 262144}
        declaration:
          declarationSchemaVersion: 1
          agentCode: doc-audit
          agentVersion: 0.1.0
          displayName: Thẩm định SAD / LLD / Sizing theo checklist C4 96 tiêu chí
          integration: {mode: dynamic, code: DOCAUDIT, description: "Thẩm định SAD, LLD, Sizing theo checklist C4, đối chiếu liên tài liệu"}
          jobTypes:
            - {code: ARCH_DOCSET_REVIEW, name: Thẩm định bộ tài liệu SAD / LLD / Sizing, documentType: SAD, modes: [review, self_check]}
          inputs:
            - {key: sad, label: Tài liệu kiến trúc giải pháp (SAD), kind: file, purpose: subject, requirement: recommended,
               formats: [docx, pdf, md], maxFiles: 1, maxMb: 50, docType: SAD,
               description: "Cần ít nhất một trong sad / lld / sizing. Thiếu SAD thì 44 tiêu chí SAD và tiêu chí đối chiếu với SAD không được đánh giá"}
            - {key: lld, label: Tài liệu thiết kế chi tiết (LLD), kind: file, purpose: subject, requirement: recommended,
               formats: [docx, pdf, md], maxFiles: 1, maxMb: 50, docType: LLD,
               description: "Thiếu LLD thì 32 tiêu chí LLD và tiêu chí đối chiếu với LLD không được đánh giá"}
            - {key: sizing, label: Tài liệu sizing hạ tầng, kind: file, purpose: subject, requirement: recommended,
               formats: [xlsx, docx], maxFiles: 1, maxMb: 50, docType: SIZING,
               description: "Code tính lại TPS, CPU, RAM, lưu trữ từ tham số đầu vào (mô hình DAU/TPS); thiếu tham số thì các tiêu chí tính lại thành cần người kiểm tra"}
            - {key: waivers, label: Ngoại lệ đã duyệt của dự án, kind: file, purpose: reference, requirement: optional,
               formats: [yaml], maxFiles: 1, maxMb: 1,
               description: "waivers.yaml do hội đồng duyệt (mẫu: assets/waivers.example.yaml); code áp sau khi chấm, không đưa vào prompt"}
          options:
            - {key: ma-du-an, label: Mã dự án, type: string, required: true,
               description: "Chữ, số, '.', '_', '-'; dùng làm tên run và thư mục dữ liệu dự án"}
            - {key: ky, label: Kỳ thẩm định (YYYY-H1 / YYYY-H2), type: string, required: false,
               description: "Mặc định là nửa năm hiện tại"}
            - {key: khong-llm, label: Chỉ kiểm tra deterministic (không gọi LLM), type: boolean, default: false, required: false}
          masking: {by: none, kinds: [], description: "Agent không che dữ liệu: trích dẫn giữ nguyên văn tài liệu để người thẩm định đối chiếu"}
          outputs:
            checklist: {criteriaSetId: c4-arch-checklist-96}
            artifacts: [{kind: report, formats: [md], releaseDefault: true}]
          criteriaSets: [{setId: c4-arch-checklist-96, kind: checklist, bundled: true}]
          ai: {askGranularity: batch, needsTools: false}   # tối đa 20 tiêu chí mỗi lời gọi, mỗi tiêu chí đúng một kết quả
          capabilities: {repoRead: false, rescore: false, publishChecklist: false, selfCheck: true, quotaResume: true}
          eval: {config: "src.evaluation.runner của repo nguồn agent-document-review, so với samples/*/expected_results.json"}
```

## Input

| Key (card) | Tham số `run_audit.py` | Bắt buộc | Định dạng | Ghi chú |
|---|---|---|---|---|
| `sad` | `--sad` | ít nhất một trong ba | .docx / .pdf / .md, ≤ 50 MB | Tài liệu kiến trúc giải pháp |
| `lld` | `--lld` | ít nhất một trong ba | .docx / .pdf / .md, ≤ 50 MB | Tài liệu thiết kế chi tiết |
| `sizing` | `--sizing` | ít nhất một trong ba | .xlsx / .docx, ≤ 50 MB | Tham số sizing được bóc tách từ bảng |
| `waivers` | `--waivers` | không | .yaml | Ngoại lệ đã duyệt. Không dùng cùng `--projects-dir` |
| `ma-du-an` | `--ma-du-an` / `--project` | có | chuỗi | VD `GenSlide` |
| `ky` | `--ky` / `--period` | không | `YYYY-H1` / `YYYY-H2` | Mặc định là kỳ hiện tại |
| `khong-llm` | `--khong-llm` / `--no-llm` | không | cờ | Chỉ chạy 19 tiêu chí deterministic, không gửi tài liệu đi đâu |
| (LLM) | `--provider`, `--model`, `--base-url`, `--effort` | không | | `anthropic_api` \| `claude_cli` \| `openai_api`. Khoá API **chỉ** đọc từ biến môi trường `ANTHROPIC_API_KEY` / `OPENAI_API_KEY` |
| | `--output-dir` | có | thư mục | Nơi ghi kết quả |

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

1. **Xác định đầu vào.** Hỏi người dùng các file SAD / LLD / sizing nếu họ chưa đưa. Mã dự án: lấy theo lời người
   dùng, không có thì lấy tên thư mục chứa tài liệu và báo lại. Kỳ: mặc định là kỳ hiện tại.

2. **Cài môi trường** (một lần, Python ≥ 3.11):

   ```bash
   python -m venv .venv
   .venv/bin/python -m pip install -r <skill>/scripts/requirements.txt    # Windows: .venv\Scripts\python
   ```

   Trên Windows, nếu import báo `DLL load failed ... Application Control policy has blocked this file`, xem
   [references/troubleshooting.md](references/troubleshooting.md).

3. **Chọn cách gọi LLM**, theo thứ tự:
   - Có `ANTHROPIC_API_KEY`: dùng `--provider anthropic_api`. Đây là cách dùng cho thẩm định chính thức, và là cách duy
     nhất đọc được sơ đồ (hình).
   - Không có key nhưng `claude auth status` cho thấy đã đăng nhập: dùng `--provider claude_cli`, đặt
     `CLAUDE_CLI_PATH` nếu `claude` không có trong PATH. Chỉ dùng khi người dùng tự chạy cho mình. Hình không được
     đọc. Đọc [references/claude-cli-subscription.md](references/claude-cli-subscription.md).
   - Không có cả hai: chạy `--khong-llm` và nói rõ rằng chỉ 19/96 tiêu chí được chấm.

   Tài liệu được gửi tới nhà cung cấp LLM. Nếu tài liệu là tài liệu nội bộ thật và người dùng chưa nói đã được phép,
   hãy nhắc họ trước khi chạy.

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
