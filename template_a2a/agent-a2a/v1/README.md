# Hợp đồng tích hợp agent A2A v1 (`urn:agent-review:review:v1`)

Đây là hợp đồng chuẩn để tích hợp agent vào nền tảng Agent Review. Đây là hợp đồng kết nối agent **duy nhất** (quyết định 10/12/2026). Contract 1.2 (Agent Task API) đã ngừng (lưu trữ ngoài bộ đầu vào); agent cũ dựng lại theo A2A.

**Phiên bản 1.10.0** (12/12/2026, CR-contract-a2a-zip-source-delivery): `Repository.origin` / `archiveFormat` cho mã nguồn .zip người chạy tải lên (`origin: upload`, giao nguyên trạng qua `archiveV2`); `repo.access` thêm `upload`; chỉ thêm trường tuỳ chọn và nhánh mới nên tăng MINOR; agent 1.9.0 không phải đổi và không bao giờ nhận lệnh `upload`. Thay đổi của 1.9.0 (CR-contract-a2a-nq-deviation-types) và 1.8.0 (CR-03) ở bảng lịch sử bên dưới. B4 đặc tả ở hợp đồng LLM gateway riêng theo chuẩn API VNPT: [`../../llm-gateway/v1/openapi.yaml`](../../llm-gateway/v1/openapi.yaml) (đi kèm bản 1.1.0).

**Gọi LLM: đúng hai cách.** Cả hai đều dùng kết nối AI (khoá, loại LLM, model) mà người chạy tạo ở Cấu hình AI:
1. **Qua LLM gateway** (`llmAccess.modes` có `gateway`, mặc định): lệnh có `execution`, agent gọi gateway bằng run token. Khoá nằm ở gateway; gateway giữ trần chi phí, che dữ liệu, đếm usage.
2. **Agent tự gọi** (`direct`): người tạo agent khai trong card loại kết nối nhận (`direct.providerTypes`) và khoá công khai. Nền tảng mã hoá khoá của kết nối AI rồi giao trong `directLlm.credential`; agent gọi thẳng nhà cung cấp và tự báo usage.

Agent không dùng LLM thì khai `[none]`.

Lịch sử phiên bản:
- 1.1.0 — chế độ gọi LLM trực tiếp: `llmAccess` trong card, `directLlm` trong `ar.run.v1`. Khoá AI được mã hoá bằng phong bì `RSA-OAEP-256+A256GCM` cho khoá công khai của agent.
- 1.1.0 — `usage.calls` và `usage.byModel`: đúng số mà API LLM trả về, tách theo model, để nền tảng tính usage và chi phí. `error.json` cũng có `usage`.
- 1.2.0 — `llmAccess.modes` có thêm `none`: agent khai không dùng LLM. Nền tảng không bắt chọn kết nối AI, không mở phiên gateway, lệnh không có `execution` / `directLlm`. `none` phải đứng một mình. Thiếu `llmAccess` = `[gateway]`; có `gateway` thì `wires` phải có ít nhất một wire.
- 1.3.0 — usage có định danh và cộng dồn:
  - `byModel[]` thêm `durationMs` và `requestIds` (id API trả về cho từng lần gọi; bắt buộc với `via: direct`); `calls` = số lần thành công, `failedCalls` = số lần lỗi.
  - Callback đang chạy mang `statusUpdate.metadata.usage` (bắt buộc với lượt `directLlm`).
  - Nền tảng ghi mọi nguồn vào sổ `llm_usage`.
  - Đi kèm API phiên gateway 1.2.0: khi đóng phiên, gateway trả `byModel`. Từ 11/12/2026 API phiên là G1, G2 của `../../llm-gateway/v1/openapi.yaml` (bản 1.2.0 cũ đã lưu trữ ngoài bộ đầu vào).
- 1.4.0 — chế độ direct với Claude CLI: `providerTypes` có `claude_cli` thì agent tự chạy `claude -p --output-format json` (không công cụ, không MCP), không qua gateway. Kết nối có lưu token → token đi trong phong bì; không lưu → chỉ khi card khai `direct.selfCredential: [claude_cli]`, lệnh không có `credential`, agent dùng đăng nhập CLI của chính nó.
- 1.4.0 — `directLlm` mang đủ như body mở phiên gateway: thêm `modelAllowlist` (agent từ chối model ngoài danh sách), `maxOutputTokens` (trần token ra) và `connectionId` (id kết nối AI). Agent chỉ khai `modes: [direct]` thì nền tảng không mở phiên gateway, không quay về gateway: không giao được kết nối → lệnh không có `execution` / `directLlm`, agent tự báo `invalid_command` (`AGT-004`) kèm `userAction`; nền tảng hiện việc cần làm trong lỗi tiến trình.
- 1.5.0 — chốt hai cách gọi LLM ở trên. `direct.selfCredential` (1.4.0, agent dùng đăng nhập riêng khi kết nối không lưu token) **ngừng dùng**: schema còn giữ để card cũ hợp lệ, nền tảng bỏ qua. `directLlm.credential` bắt buộc.
- 1.6.0 — LLM gateway (B4) nhận `stream: true`: trả luồng SSE dạng Anthropic Messages (`message_start` … `message_stop`, `ping` 15 giây, `error` giữa luồng). REST (`stream: false`) vẫn là mặc định. Thêm mã lỗi `408`, `415`, `529` (+ `retry-after`) và trần mặc định (thân 32 MB, đọc thân 30 giây, JSON ≤ 64 tầng), khớp SRS V1.9 mục 2.3.15. Cách 2 (direct): agent tự áp giới hạn tương đương. Tương thích ngược: agent 1.5.0 không phải đổi.
- 1.6.0 — `X-API-Key` là khoá **riêng mỗi phiên bản agent** (thay khoá dùng chung `A2A_API_KEY`): mục đích, cách sinh (32 byte ngẫu nhiên, base64url 43 ký tự), nền tảng nhận 32–256 ký tự và lưu AES-256-GCM, agent so thời gian hằng, nên nhận hai khoá khi đổi khoá, cách thử khoá (HTTP 200 + `-32001` = đúng, 401 = sai). Ghi rõ dữ liệu đi nguyên văn qua URL ký sẵn, agent tự ẩn. Không đổi schema.

- 1.7.0 — CR-01 (11/12/2026): B4 chuyển sang hợp đồng `llm-gateway/v1` 1.0.0 theo chuẩn API VNPT — `POST {gatewayUrl}/api/v1/messages`, phản hồi `ApiResponse<T>` có `transactionId`, luồng SSE mỗi sự kiện là một `ApiResponse<T>` (`message_start`, `delta`, `message_end`, `error`), bảng mã `LLMGW-*`. Trong hợp đồng này chỉ **bổ sung**: `wire` / `wires` nhận `vnpt_llm_v1` (gateway nền tảng chỉ phục vụ giá trị này), `anthropic_messages` ngừng dùng cho gateway nền tảng. A0–A4, P3, E1, E2, B5 và mọi schema A2A khác không đổi. Agent dùng cách 2 (direct) không phải đổi; agent dùng cách 1 đổi client gọi gateway và khai `wires: [vnpt_llm_v1]`.

| Bản | Ngày | Thay đổi |
|---|---|---|
| 1.10.0 | 12/12/2026 (CR-contract-a2a-zip-source-delivery) | **`Repository`**: thêm `origin` (`scm` mặc định \| `upload`) và `archiveFormat` (`tar.gz` mặc định \| `zip`); `origin: upload` = .zip người chạy tải lên, giao nguyên trạng qua `archiveV2`, chỉ V2, không `scmConnectionId` / `cloneUrl` / `credential`; `scmConnectionId` chỉ bắt buộc khi không phải `upload`. **`RunCommand.repositories`**: có `upload` thì chỉ một phần tử. **`repo.access`** +`upload`. Agent giải nén phòng thủ, vi phạm → `INPUT-004`. Mọi tài liệu 1.9.0 vẫn hợp lệ; nền tảng chỉ gửi `upload` cho card khai `upload`; Agent Card khác, `protocolVersion`, extension URI không đổi. |
| 1.9.0 | 12/12/2026 (CR-contract-a2a-nq-deviation-types) | **`ResultDocument.findings[]`**: `deviationType` +3 giá trị cho agent đối chiếu hai tài liệu (NQ) — `version_mismatch` = lệch phiên bản, `missing_in_later_document` = URD có – SRS thiếu, `extra_in_later_document` = SRS thừa; `fixLocation` +`approver_confirm` = Người phê duyệt (cặp Ghép chờ xác nhận / Mâu thuẫn). Chỉ mở rộng enum, giá trị cũ giữ nghĩa. Nền tảng nhận schema 1.9.0 trước khi agent gửi giá trị mới; Agent Card, `protocolVersion`, extension URI không đổi. |
| 1.8.0 | 11/12/2026 (CR-03) | **`knowledge[]`**: khuôn tối thiểu đóng băng `$defs/KnowledgeItem` = `{type, url, sha256, sizeBytes, expiresAt}`, cả năm trường bắt buộc (thay khuôn `{set, ref}` chưa đóng băng; quyết định chủ dự án giữ ở `v1`); nội dung từng loại gói ở mốc sau. **Song song:** hiệu lực = min(`RUN_CONCURRENCY`, `maxActiveTasks`); `-32005` → G2 + trả về hàng đợi có lùi thời gian; agent nhiều bản phải dùng chung trạng thái task; `-32001` với task đã giao = agent mất task. **PAT:** PAT chỉ đọc của người chạy, giao theo lượt, hết hiệu lực tại `limits.deadline`; tài khoản dịch vụ ở mốc sau. **URL ký sẵn:** cấp lúc giao, riêng mỗi lần thử, hết hạn tại `limits.deadline` (≤ 24 giờ, ≤ 7 ngày). **Phiên gateway:** `sessionKey = {commandId}-{attempt}` (llm-gateway 1.1.0). Dọn chữ cũ trong schema; ví dụ dùng `ar-llm-gateway:9311`. Agent đóng gói sẵn (`knowledge: []`) và agent mẫu không phải đổi code. |

| Tệp | Nội dung |
|---|---|
| [openapi.yaml](openapi.yaml) | Toàn bộ API, gồm:<br>• agent phải cài: card, `/health`, `/a2a` với `SendMessage` / `GetTask` / `CancelTask`;<br>• agent gọi đi: webhook `statusUpdate`, ghi khe ra S3.<br>B4 (LLM gateway) đặc tả ở [`../../llm-gateway/v1/openapi.yaml`](../../llm-gateway/v1/openapi.yaml). Có ví dụ đầy đủ. |
| [a2a.schema.json](a2a.schema.json) | JSON Schema 2020-12, độc lập, không tham chiếu tệp nào khác |
| [vi-du-api-curl.md](vi-du-api-curl.md) | Danh sách API A0–A4, P3, E1, E2, B4, B5 theo hai chiều; mỗi API có lệnh `curl`, request, response lấy từ lượt chạy thật của `agent-urd-sample` 0.6.0, kèm giải thích và mã lỗi |

Các schema gốc trong `a2a.schema.json` (`$defs`):

| Schema | Dùng cho |
|---|---|
| `AgentCard` | `GET /.well-known/agent-card.json`. Phần `params` của extension là `AgentReviewExtension`, trong đó `declaration` là `AgentDeclaration` |
| `JsonRpcRequest`, `JsonRpcResponse`, `JsonRpcError` | `POST /a2a` |
| `RunCommand` | `ar.run.v1`: data part của `SendMessage` |
| `StatusUpdateEvent` | callback agent gửi về nền tảng (`Progress` khi đang chạy) |
| `ResultDocument`, `ItemResult` | khe `result` |
| `ErrorDocument`, `UserAction` | `error.json` (`ar.error.v1`) |
| `KnowledgeItem` | một mục `knowledge[]` của `ar.run.v1` (1.8.0) |
| `LlmAccess`, `DirectLlm`, `CredentialEnvelope`, `DirectCredentialPayload` | khai cách dùng LLM: `none` (1.2.0), `gateway`, `direct` (1.1.0) |
| `Usage`, `UsageByModel` | token theo model để tính usage / chi phí |

Tự kiểm tra (Python):

```python
bundle = json.load(open("a2a.schema.json"))
Draft202012Validator({**bundle, "$ref": "#/$defs/ResultDocument"}).validate(doc)
```

Hợp đồng đã được kiểm bằng:
- test của agent mẫu `agent-urd-sample/tests`: card, request, response, mọi callback, `result` và `error.json` đều được kiểm theo bundle;
- test của nền tảng `platform-full/app/tests/test_a2a_agent.py`: lệnh `SendMessage` mà nền tảng thật gửi đi được kiểm theo `JsonRpcRequest`.

Hướng dẫn tích hợp: [huong-dan-tich-hop-agent-a2a.md](../../../../ke-hoach/20261210-tich-hop-a2a/huong-dan-tich-hop-agent-a2a.md).

Quy tắc phiên bản:
- Thêm trường tuỳ chọn thì tăng bản MINOR, ghi trong `info.version` của `openapi.yaml`; chỉ ghi rõ / sửa mô tả thì tăng PATCH.
- Đổi hoặc bỏ trường, hay đổi nghĩa của trường, thì phải lên `v2`, tạo thư mục mới.
