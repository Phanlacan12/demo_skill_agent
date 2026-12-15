# Ví dụ API A2A bằng curl — nền tảng ⇄ agent (hợp đồng `agent-a2a/v1` 1.10.0, LLM gateway `llm-gateway/v1` 1.1.0)

Tài liệu này liệt kê **mọi lời gọi** giữa nền tảng Agent Review và một agent A2A, theo hai chiều, mỗi lời gọi có lệnh `curl`, request, response và giải thích. Đặc tả gốc là [openapi.yaml](openapi.yaml) và [a2a.schema.json](a2a.schema.json); khi tài liệu này và đặc tả khác nhau, theo đặc tả.

**Ví dụ lấy từ đâu.** Request và response dưới đây ghi lại từ một lượt chạy thật của agent mẫu `agent-urd-sample` (0.6.0, và card kiểu 0.5.0 cho cách gọi qua gateway) ngày 10/12/2026, với S3, webhook, LLM gateway và nhà cung cấp AI giả của bộ kiểm thử agent. Đã đổi:
- địa chỉ máy thử (`127.0.0.1:<cổng>`) → địa chỉ triển khai (`agent-urd-sample-0-6-0:8080`, `platform:8820`, `ar-llm-gateway:9311`, `api.anthropic.com`);
- giá trị bí mật → chỗ giữ chỗ trong `<…>`;
- chuỗi dài (prompt, khoá công khai, phong bì, các mục kết quả) → cắt bớt, đánh dấu `…`.

Mọi giá trị khác (taskId, sha256, usage, nội dung kết quả, mã lỗi) giữ nguyên như agent trả.

---

## 1. Danh sách API

| # | Chiều | Lời gọi | Xác thực | Khi nào |
|---|---|---|---|---|
| A0 | nền tảng → agent | `GET /health` | không | kiểm còn sống (k8s probe, nền tảng) |
| A1 | nền tảng → agent | `GET /.well-known/agent-card.json` | không | Kiểm tra / Đăng ký phiên bản; mỗi 60 s để biết agent còn sống, card có đổi |
| A2 | nền tảng → agent | `POST /a2a` · `SendMessage` | `X-API-Key` | giao một lượt chạy (`ar.run.v1`) |
| A3 | nền tảng → agent | `POST /a2a` · `GetTask` | `X-API-Key` | đối soát một lần khi quá hạn mà chưa có callback kết thúc; thử khoá |
| A4 | nền tảng → agent | `POST /a2a` · `CancelTask` | `X-API-Key` | người dùng huỷ, quá hạn |
| E1 | agent → S3 | `GET <URL ký sẵn>` | chữ ký trong URL | tải tài liệu đầu vào, bản chụp kho, bộ tiêu chí |
| P3 | agent → nền tảng | `POST /api/v1/a2a/webhook/{ref}` | `Bearer <token của task>` | báo trạng thái, tiến độ, usage; báo kết thúc |
| E2 | agent → S3 | `PUT <URL ký sẵn>` | chữ ký trong URL | ghi khe `result`, `artifact-n`, hoặc `error.json` |
| B4 | agent → LLM gateway | `POST {gatewayUrl}/api/v1/messages` | `Bearer <runToken>` | **cách 1** — gọi AI qua LLM gateway (hợp đồng `llm-gateway/v1`, chuẩn VNPT) |
| B5 | agent → nhà cung cấp AI | `POST {baseUrl}/v1/messages` (hoặc Claude CLI) | khoá của kết nối AI (`x-api-key`) | **cách 2** — agent tự gọi AI |

- **Agent cài** A0–A4. **Agent gọi** E1, P3, E2, và B4 hoặc B5 tuỳ cách gọi LLM.
- Agent **không** gọi API nào khác của nền tảng: không đăng nhập, không đọc cơ sở dữ liệu. Đầu vào / đầu ra đi qua URL S3 ký sẵn có trong lệnh; trạng thái đi qua một webhook.
- Cách gọi LLM do card khai ở `llmAccess.modes`. Mỗi lượt chạy chỉ có **một** trong hai: `execution` (cách 1, B4) hoặc `directLlm` (cách 2, B5). Agent khai `[none]` thì lệnh không có cả hai.

**Trình tự một lượt chạy thành công** (đúng thứ tự trong lượt ghi lại, cách 2):

```
nền tảng ──A2 SendMessage──────────────▶ agent      ◀── trả ngay TASK_STATE_SUBMITTED
         ◀─P3 WORKING read_started─────── agent
                          agent ──E1 GET──▶ S3       (urd.md, ph1.tar.gz)
         ◀─P3 WORKING read_completed / scoring_progress (nhiều lần)
                          agent ──B5 POST──▶ nhà cung cấp AI   (cách 1: B4 → LLM gateway)
         ◀─P3 WORKING "Đã gọi AI 1 lần" + metadata.usage
                          agent ──E2 PUT──▶ S3       (result, artifact-1)
         ◀─P3 COMPLETED final=true ─────── agent     (ghi khe TRƯỚC, callback kết thúc SAU)
nền tảng ──A3 GetTask (chỉ khi quá hạn)──▶ agent
```

---

## 2. Quy ước chung

Biến dùng trong các lệnh `curl`:

```bash
AGENT=http://agent-urd-sample-0-6-0:8080        # mỗi phiên bản agent một địa chỉ (Service k8s / service compose)
KEY='<khoá API của phiên bản>'                   # riêng mỗi phiên bản agent (agent đọc AR_API_KEY); lab k8s dùng secret agent-review-env/A2A_API_KEY
```

Gọi từ máy dev: agent nằm trong mạng nội bộ, nên chạy `curl` từ một container cùng mạng (`docker compose exec platform …`), hoặc mở cổng trên cụm:

```bash
kubectl -n agent-review-test port-forward svc/agent-urd-sample-0-6-0 8080:8080   # rồi AGENT=http://localhost:8080
```

**JSON-RPC 2.0.** A2–A4 dùng chung một đường `POST $AGENT/a2a`, khác nhau ở `method`. Thân luôn là:

```json
{"jsonrpc": "2.0", "id": "<id của lời gọi>", "method": "SendMessage | GetTask | CancelTask", "params": {…}}
```

Agent trả HTTP 200 với `result` (thành công) hoặc `error` (lỗi nghiệp vụ). Lỗi xác thực trả HTTP 401.

| Mã `error.code` | Khi nào |
|---|---|
| `-32700` | Thân không phải JSON |
| `-32600` | Yêu cầu sai |
| `-32601` | `method` không hỗ trợ |
| `-32602` | Thiếu `ar.run.v1` hoặc sai `agentCode` / `agentVersion` |
| `-32001` | Không có task; sai / thiếu `X-API-Key` (kèm HTTP 401) |
| `-32005` | Agent đang bận (đã đủ `limits.maxActiveTasks`) — không phải lỗi: nền tảng đóng phiên gateway vừa mở (G2), trả lượt về hàng đợi có lùi thời gian, giao lại sau. Số lượt giao song song = min(`RUN_CONCURRENCY` của nền tảng, `maxActiveTasks`) |

**Trạng thái task A2A** dùng trong A2, A3, A4, P3: `TASK_STATE_SUBMITTED` → `TASK_STATE_WORKING` → một trạng thái kết thúc `TASK_STATE_COMPLETED` / `TASK_STATE_FAILED` / `TASK_STATE_CANCELED` / `TASK_STATE_REJECTED`.

---

## 3. Nền tảng gọi xuống agent

### A0 — `GET /health`

```bash
curl -s $AGENT/health
```

Response `200`:

```json
{"status": "UP"}
```

Không cần khoá. Dùng cho readiness / liveness probe. Trả 200 nghĩa là tiến trình agent đang nhận yêu cầu; không nói gì về việc gọi được AI hay S3.

### A1 — `GET /.well-known/agent-card.json`

```bash
curl -s $AGENT/.well-known/agent-card.json
```

Response `200` (agent 0.6.0, rút gọn `declaration`):

```json
{
  "name": "Kiểm URD theo biểu mẫu (mẫu A2A)",
  "version": "0.6.0",
  "supportedInterfaces": [{"url": "http://agent-urd-sample-0-6-0:8080/a2a", "protocolBinding": "JSONRPC"}],
  "securitySchemes": {"arKey": {"apiKeySecurityScheme": {"location": "header", "name": "X-API-Key"}}},
  "security": [{"arKey": []}],
  "defaultInputModes": ["application/json"], "defaultOutputModes": ["application/json"],
  "skills": [{"id": "score", "name": "Kiểm URD theo biểu mẫu", "description": "Đọc URD và đối chiếu từng mục với biểu mẫu", "tags": ["review", "urd"]}],
  "capabilities": {
    "streaming": false,
    "pushNotifications": true,
    "extensions": [{
      "uri": "urn:agent-review:review:v1",
      "required": true,
      "params": {
        "apiVersion": "v1",
        "agentCode": "agent-urd-sample",
        "agentVersion": "0.6.0",
        "providerFeatures": ["structured_output", "prompt_cache"],
        "llmAccess": {
          "modes": ["direct"],
          "direct": {
            "providerTypes": ["anthropic_api", "claude_cli"],
            "needs": ["apiKey", "model", "baseUrl"],
            "credentialEncryption": {
              "alg": "RSA-OAEP-256+A256GCM",
              "keyId": "fcO-ILwk4EUPoaH-lEcZlBDfULt7PskfwVAOR10hCTI",
              "publicKeyJwk": {"kty": "RSA", "n": "m-Jwe_a33dhYksZQ…", "e": "AQAB", "kid": "fcO-ILwk4EUPoaH-lEcZlBDfULt7PskfwVAOR10hCTI"}
            }
          }
        },
        "operations": [{"name": "score", "outputSlots": [
          {"name": "result", "maxBytes": 4194304, "mediaType": "application/json", "required": true, "label": "Kết luận theo mục biểu mẫu", "display": "table"},
          {"name": "artifact-1", "maxBytes": 1048576, "mediaType": "text/markdown", "required": false, "label": "Báo cáo kiểm biểu mẫu", "display": "markdown", "fileName": "bao-cao-bieu-mau.md"}]}],
        "limits": {"maxActiveTasks": 2, "maxRequestBytes": 262144},
        "declaration": {"agentCode": "agent-urd-sample", "agentVersion": "0.6.0", "displayName": "Kiểm URD theo biểu mẫu (mẫu A2A)",
                        "integration": {"mode": "dynamic", "code": "URDBM"},
                        "jobTypes": [{"code": "URD_FORM_REVIEW", "documentType": "URD", "modes": ["review", "self_check"]}],
                        "inputs": ["… urd (file, bắt buộc), bieu-mau (file, nên có), code (repo, access: [pat]) …"],
                        "masking": {"by": "agent", "kinds": ["EMAIL", "PHONE"]}, "…": "…"}
      }
    }]
  }
}
```

Giải thích các trường nền tảng đọc:
- `supportedInterfaces[0].url`: địa chỉ nền tảng gọi A2–A4. Phải trỏ về chính agent này (đặt bằng biến `AGENT_PUBLIC_URL`).
- `securitySchemes` / `security`: agent đòi `X-API-Key`.
- `capabilities.pushNotifications: true`: bắt buộc, vì kết quả về bằng webhook P3.
- `extensions[uri=urn:agent-review:review:v1].params`: phần riêng của Agent Review.
  - `agentCode` / `agentVersion`: định danh phiên bản. Mỗi phiên bản một địa chỉ; đổi card thì tăng phiên bản.
  - `llmAccess`: **cách gọi LLM**. Ở đây `modes: ["direct"]`, tức cách 2 (agent tự gọi, không dùng LLM gateway). Agent nhận kết nối AI loại `anthropic_api` và `claude_cli`. `credentialEncryption.publicKeyJwk` là khoá **công khai** để nền tảng niêm phong khoá AI giao cho agent. Agent dùng cách 1 thì khai `modes: ["gateway"]`, không có khối `direct`.
  - `operations[].outputSlots`: các khe đầu ra. Nền tảng ký một URL PUT cho mỗi khe trong lệnh A2.
  - `declaration`: nền tảng dựng form chạy, nhãn và trang kết quả từ phần này.

### A2 — `POST /a2a` · `SendMessage`: giao một lượt chạy

```bash
curl -s -X POST $AGENT/a2a \
  -H "X-API-Key: $KEY" -H 'Content-Type: application/json' \
  -d @send-message.json
```

`send-message.json` — **cách 2** (agent tự gọi AI, lệnh mang `directLlm`):

```json
{
  "jsonrpc": "2.0",
  "id": "100000000000000101-1",
  "method": "SendMessage",
  "params": {
    "message": {
      "messageId": "100000000000000101-1",
      "role": "ROLE_USER",
      "parts": [{
        "mediaType": "application/json",
        "data": {
          "schema": "ar.run.v1",
          "operation": "run",
          "agentCode": "agent-urd-sample",
          "agentVersion": "0.6.0",
          "correlation": {"jobId": "THU1", "commandId": "100000000000000101", "attempt": 1, "mode": "review",
                          "waybillNo": "J-20261210-00001", "jobType": "URD_FORM_REVIEW"},
          "limits": {"deadline": "2030-01-01T00:00:00Z"},
          "inputs": [{"key": "urd", "files": [{"fileId": "f1", "format": "md", "name": "urd.md",
            "ref": {"url": "http://platform:8820/s3/ar-originals/THU1/in/1-URD.md?m=GET&exp=…&sig=…",
                    "sha256": "71326a3accbb58f93e683cea94f2604b0291c4c72d51d4a6c4a9957fff446a31", "sizeBytes": 470}}]}],
          "repositories": [{"subsystemCode": "PH1", "scmConnectionId": "scm1", "repositoryPath": "nhom/kho",
            "commitV2": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            "archiveV2": {"url": "http://platform:8820/s3/ar-work/THU1/src/1-PH1.tar.gz?m=GET&exp=…&sig=…",
                          "sha256": "05fd14499ddd9d7731783eef71df33d62f8a0994d411fa9c2846a89eebe793cd", "sizeBytes": 116}}],
          "directLlm": {
            "providerType": "anthropic_api",
            "model": "claude-sonnet-5-5",
            "modelAllowlist": ["claude-sonnet-5-5"],
            "maxOutputTokens": 8192,
            "baseUrl": "https://api.anthropic.com",
            "dataBoundary": "external_masked",
            "connectionId": "aiThu01",
            "credential": {"keyId": "fcO-ILwk4EUPoaH-lEcZlBDfULt7PskfwVAOR10hCTI", "alg": "RSA-OAEP-256+A256GCM",
                           "ciphertext": "b328hDilmhgCpRAfe_Gk5pEzlc0F9XUk…"}
          },
          "output": {"expiresAt": "2030-01-01T00:00:00Z", "slots": [
            {"name": "result", "url": "http://platform:8820/s3/ar-exchange/THU1/1/result?m=PUT&exp=…&sig=…",
             "maxBytes": 1048576, "object": {"bucket": "ar-exchange", "key": "THU1/100000000000000101/result"}},
            {"name": "artifact-1", "url": "http://platform:8820/s3/ar-artifacts/THU1/1/artifact-1?m=PUT&exp=…&sig=…",
             "maxBytes": 1048576, "object": {"bucket": "ar-artifacts", "key": "THU1/100000000000000101/artifact-1"}}]},
          "errorOutput": {"url": "http://platform:8820/s3/ar-exchange/THU1/1/error.json?m=PUT&exp=…&sig=…", "maxBytes": 65536}
        }
      }]
    },
    "configuration": {
      "blocking": false,
      "pushNotificationConfig": {
        "url": "http://platform:8820/api/v1/a2a/webhook/7536794973148097058",
        "token": "<token của task>",
        "authentication": {"scheme": "Bearer", "credentials": "<token của task>"}
      }
    }
  }
}
```

**Cách 1** (qua LLM gateway): thay khối `directLlm` bằng `execution` (giá trị lấy từ lượt chạy cách 1):

```json
"execution": {
  "gatewayUrl": "http://ar-llm-gateway:9311",
  "runToken": "<runToken của phiên>",
  "wire": "vnpt_llm_v1",
  "providerType": "anthropic_api",
  "dataBoundary": "external_masked",
  "models": {"default": "claude-sonnet-5-5"},
  "provider": {"connectionId": "C1", "providerType": "anthropic_api", "model": "claude-sonnet-5-5",
               "keySource": "personal", "region": "external_masked"}
}
```

Response `200` — trả **ngay**, công việc chạy nền:

```json
{
  "jsonrpc": "2.0",
  "id": "100000000000000101-1",
  "result": {
    "id": "a6364a9e-675e-4ac5-9055-c8a9caef6405",
    "contextId": "d50f1634-d84d-4508-a053-362d50d86e49",
    "status": {"state": "TASK_STATE_SUBMITTED", "timestamp": "2026-12-10T15:40:19Z"}
  }
}
```

Giải thích:
- **`messageId` = `<commandId>-<attempt>`**: khoá idempotent. Gửi lại cùng `messageId` (mạng chập chờn, nền tảng khởi động lại) thì agent trả **cùng task**, không chạy lần hai. Lần thử lại sau lỗi tăng `attempt` (đếm từ 1): lần thử mới có task, webhook token, URL ký sẵn và phiên gateway mới (`sessionKey = <commandId>-<attempt>`; nền tảng đóng phiên của lần thử trước bằng G2 trước khi mở phiên mới).
- **`result.id`** là `taskId` của agent. Nền tảng lưu lại để dùng cho A3 / A4 và để khớp callback P3.
- **`parts[0].data`** là lệnh `ar.run.v1`:
  - `correlation`: định danh lượt chạy (tiến trình, lệnh, lần thử, vận đơn). Agent chép `jobId`, `commandId` vào kết quả.
  - `limits.deadline`: hạn chót. Quá hạn mà chưa có callback kết thúc, nền tảng gọi A3 rồi A4 và báo lỗi quá hạn. Lệnh có thể kèm `costCapUsd`, `aiConcurrency`, `confidenceMin`.
  - `inputs[].files[].ref`: URL GET ký sẵn + `sha256` + `sizeBytes`. Agent phải kiểm `sha256` sau khi tải (E1). Mọi URL ký sẵn (GET và PUT) cấp lúc giao, hết hạn tại `limits.deadline` (mặc định 4 giờ, ≤ 24 giờ); hết hạn → `INPUT-003` retryable.
  - `repositories[].archiveV2`: bản chụp kho đúng commit, do nền tảng chụp. Card khai `repo.access: [pat]` thì nền tảng gửi `cloneUrl` + `credential` = PAT chỉ đọc **của người chạy**, giao theo lượt, agent không dùng sau `limits.deadline` (`credential.expiresAt`).
  - `repositories[]` dạng **.zip người chạy tải lên** (1.10.0, chỉ gửi cho card khai `repo.access` có `upload`): `origin: upload`, `archiveFormat: zip`, chỉ V2; `archiveV2` là chính tệp .zip đã quét (nền tảng không giải nén, không đóng gói lại), `commitV2` là commit người chạy khai, `repositoryPath` là tên tệp; mảng chỉ có phần tử này. Ví dụ một phần tử (ví dụ dựng theo lược đồ, không lấy từ lượt chạy thật):

    ```json
    {
      "subsystemCode": "main",
      "repositoryPath": "qlvb-backend.zip",
      "origin": "upload",
      "archiveFormat": "zip",
      "commitV2": "3f9a1c7e5b2d4f6a8c0e1b3d5f7a9c2e4b6d8f01",
      "archiveV2": {
        "url": "https://s3.ar-test.svc/ar-runs/inputs/Ab3dE5gH7jK9mN1pQ3sT5v?X-Amz-Signature=<chữ ký>",
        "sha256": "5f2b8e0c4a7d19e3b6f0a2c8d4e1b7f3a9c5e2d8b4f0a6c2e8d4b0f6a2c8e4d0",
        "sizeBytes": 157286400,
        "mediaType": "application/zip"
      }
    }
    ```

    Agent tải, kiểm `sha256` (`INPUT-002`), giải nén phòng thủ theo mục 5.2 hướng dẫn (đọc theo thư mục trung tâm, local header khác → từ chối; từ chối đường dẫn tuyệt đối, ký tự ổ đĩa, `..`, `\` trong tên, symlink / hardlink, mục mã hóa, mục trùng tên kể cả chỉ khác hoa / thường; tổng ≤ 1 GB, ≤ 2.000 tệp, đếm byte thật; vi phạm hoặc .zip hỏng → `input_invalid` / `INPUT-004`, `retryable: false`).
  - `knowledge[]` (rỗng trong ví dụ này vì agent dùng bộ tiêu chí đóng sẵn): agent nhận gói nhận mỗi mục `{type, url, sha256, sizeBytes, expiresAt}` (1.8.0; `url` là URL GET ký sẵn chỉ đọc). Nội dung từng loại gói chốt ở mốc sau.
  - `options`: tham số người chạy chọn, theo `declaration.options` của card.
  - **`directLlm` (cách 2)**: kết nối AI người chạy chọn, như body nền tảng gửi gateway khi mở phiên. Khoá API **không** ở dạng rõ: `credential.ciphertext` là phong bì `RSA-OAEP-256+A256GCM` cho `keyId` của agent. Bản rõ gồm `{apiKey, commandId, agentCode, agentVersion, exp}`; agent mở bằng khoá bí mật của mình và phải kiểm bốn trường ràng buộc khớp lệnh, sai thì báo `invalid_command`. Agent chỉ dùng model trong `modelAllowlist`, không xin quá `maxOutputTokens`. Với `providerType: claude_cli` không có `baseUrl`; token gói thuê bao đi trong phong bì như khoá API.
  - **`execution` (cách 1)**: agent chỉ nhận `runToken` của phiên gateway, không thấy khoá. Agent chỉ được gửi `runToken` tới đúng `gatewayUrl` của nền tảng.
  - `output.slots[]`: URL PUT ký sẵn cho từng khe, kèm `maxBytes`. `errorOutput.url`: chỗ ghi `error.json` khi lỗi.
- **`configuration.pushNotificationConfig`**: webhook P3. `url` riêng cho lượt chạy; `token` ngẫu nhiên ≥ 32 byte, riêng mỗi task, hết hạn tại hạn chót + 1 giờ. `blocking: false`: agent không giữ kết nối tới khi xong.

### A3 — `POST /a2a` · `GetTask`

```bash
curl -s -X POST $AGENT/a2a -H "X-API-Key: $KEY" -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":"gt-1","method":"GetTask","params":{"id":"a6364a9e-675e-4ac5-9055-c8a9caef6405"}}'
```

Response `200` (task đã xong):

```json
{"jsonrpc": "2.0", "id": "gt-1",
 "result": {"id": "a6364a9e-675e-4ac5-9055-c8a9caef6405", "contextId": "d50f1634-d84d-4508-a053-362d50d86e49",
            "status": {"state": "TASK_STATE_COMPLETED", "timestamp": "2026-12-10T15:40:19Z"}}}
```

Nền tảng **không hỏi lặp**. Chỉ gọi A3 trong hai trường hợp:
- **Đối soát một lần** khi quá hạn chót mà chưa nhận callback kết thúc. Trạng thái kết thúc thì nền tảng đọc khe như khi nhận callback; còn chạy hoặc không trả lời thì gọi A4.
- **Thử khoá** trước khi Đưa vào dùng: gọi với một id không tồn tại. Nhận "Không có task" nghĩa là khoá đúng; nhận 401 thì chặn.

### A4 — `POST /a2a` · `CancelTask`

```bash
curl -s -X POST $AGENT/a2a -H "X-API-Key: $KEY" -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":"cc-1","method":"CancelTask","params":{"id":"98351fc2-7ef1-456e-949f-775987410c9b"}}'
```

Response `200` (task này đã kết thúc bằng lỗi trước khi huỷ, nên agent trả nguyên trạng thái):

```json
{"jsonrpc": "2.0", "id": "cc-1",
 "result": {"id": "98351fc2-7ef1-456e-949f-775987410c9b", "contextId": "9ff711ba-550f-4017-8eac-4a8aa9910140",
            "status": {"state": "TASK_STATE_FAILED", "timestamp": "2026-12-10T15:40:19Z"}}}
```

Task còn chạy thì agent dừng ở bước an toàn kế tiếp, báo P3 `TASK_STATE_CANCELED` (`final: true`). Nếu đã gọi AI, agent ghi `error.json` có `usage`. Nền tảng gọi A4 khi người dùng huỷ tiến trình và khi quá hạn.

### Lỗi thường gặp ở A2–A4

Task không có (`GetTask` với id lạ — cũng là cách thử khoá):

```bash
curl -s -X POST $AGENT/a2a -H "X-API-Key: $KEY" -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":"gt-2","method":"GetTask","params":{"id":"khong-co-task-nay"}}'
```
```json
{"jsonrpc": "2.0", "id": "gt-2", "error": {"code": -32001, "message": "Không có task"}}
```

Sai hoặc thiếu `X-API-Key` — HTTP **401**:

```bash
curl -s -i -X POST $AGENT/a2a -H 'X-API-Key: sai-khoa' -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":"gt-3","method":"GetTask","params":{"id":"a6364a9e-675e-4ac5-9055-c8a9caef6405"}}'
```
```json
{"jsonrpc": "2.0", "id": null, "error": {"code": -32001, "message": "X-API-Key sai hoặc thiếu"}}
```

---

## 4. Agent gọi lên nền tảng và ra ngoài

### E1 — `GET` URL ký sẵn: tải đầu vào

```bash
curl -sf -o urd.md "http://platform:8820/s3/ar-originals/THU1/in/1-URD.md?m=GET&exp=…&sig=…"
echo "71326a3accbb58f93e683cea94f2604b0291c4c72d51d4a6c4a9957fff446a31  urd.md" | sha256sum -c -
```

Response `200`, thân là nội dung tệp. Trong lượt ghi lại, agent tải `urd.md` (470 byte), rồi `ph1.tar.gz` (bản chụp kho, 116 byte).
- Không gửi header xác thực: chữ ký nằm trong URL. URL sống ít nhất tới hạn chót.
- **Kiểm `sha256`** với giá trị trong lệnh; sai thì báo `input_invalid`.
- Không ghi URL ký sẵn vào log.

### P3 — `POST /api/v1/a2a/webhook/{ref}`: báo trạng thái về nền tảng

```bash
curl -s -o /dev/null -w '%{http_code}\n' -X POST "http://platform:8820/api/v1/a2a/webhook/7536794973148097058" \
  -H 'Authorization: Bearer <token của task>' -H 'Content-Type: application/a2a+json' \
  -d @status.json
```

`url` và `token` lấy nguyên từ `pushNotificationConfig` của lệnh A2. Lượt ghi lại gửi 15 callback; dưới đây là các loại.

**Bắt đầu làm** (callback đầu tiên):

```json
{"statusUpdate": {"taskId": "a6364a9e-675e-4ac5-9055-c8a9caef6405", "contextId": "d50f1634-d84d-4508-a053-362d50d86e49",
  "final": false, "status": {"state": "TASK_STATE_WORKING", "timestamp": "2026-12-10T15:40:19Z"},
  "metadata": {"progress": {"milestone": "read_started", "stepLabel": "Đọc tài liệu URD"}}}}
```

**Tiến độ** (`read_completed`, rồi `scoring_progress` kèm `done` / `total`):

```json
{"statusUpdate": {"taskId": "a6364a9e-…", "contextId": "d50f1634-…", "final": false,
  "status": {"state": "TASK_STATE_WORKING", "timestamp": "2026-12-10T15:40:19Z"},
  "metadata": {"progress": {"milestone": "read_completed", "stepLabel": "Lấy kho: PH1 nhom/kho @aaaaaaa: bản chụp thành công, 1 tệp"}}}}
```
```json
{"statusUpdate": {"taskId": "a6364a9e-…", "contextId": "d50f1634-…", "final": false,
  "status": {"state": "TASK_STATE_WORKING", "timestamp": "2026-12-10T15:40:19Z"},
  "metadata": {"progress": {"milestone": "scoring_progress", "stepLabel": "Luật đối chiếu mục Giới thiệu", "done": 1, "total": 9}}}}
```

**Sau mỗi lần gọi AI**: tiến độ kèm **usage cộng dồn**. Bắt buộc với cách 2, vì gateway không đếm hộ:

```json
{"statusUpdate": {"taskId": "a6364a9e-…", "contextId": "d50f1634-…", "final": false,
  "status": {"state": "TASK_STATE_WORKING", "timestamp": "2026-12-10T15:40:19Z"},
  "metadata": {
    "progress": {"milestone": "scoring_progress", "stepLabel": "Đã gọi AI 1 lần"},
    "usage": {"inputTokens": 100, "outputTokens": 20, "cacheReadTokens": 50, "cacheCreationTokens": 300,
              "calls": 1, "failedCalls": 0, "costUsd": 0, "models": ["claude-sonnet-5-5-20261201"],
              "byModel": [{"model": "claude-sonnet-5-5-20261201", "via": "direct", "providerType": "anthropic_api",
                           "calls": 1, "failedCalls": 0, "inputTokens": 100, "outputTokens": 20,
                           "cacheReadTokens": 50, "cacheCreationTokens": 300, "durationMs": 3, "requestIds": ["msg_1"]}]}}}}
```

**Kết thúc thành công** (gửi **sau** khi đã PUT xong các khe):

```json
{"statusUpdate": {"taskId": "a6364a9e-675e-4ac5-9055-c8a9caef6405", "contextId": "d50f1634-d84d-4508-a053-362d50d86e49",
  "final": true, "status": {"state": "TASK_STATE_COMPLETED", "timestamp": "2026-12-10T15:40:19Z"},
  "metadata": {"slotsWritten": ["result", "artifact-1"]}}}
```

**Kết thúc lỗi** (gửi **sau** khi đã PUT `error.json`):

```json
{"statusUpdate": {"taskId": "98351fc2-7ef1-456e-949f-775987410c9b", "contextId": "9ff711ba-550f-4017-8eac-4a8aa9910140",
  "final": true, "status": {"state": "TASK_STATE_FAILED", "timestamp": "2026-12-10T15:40:19Z"},
  "metadata": {"errorCode": "invalid_command", "retryable": false}}}
```

Nền tảng trả **thân rỗng**, chỉ có mã HTTP:

| Mã | Nghĩa | Agent làm gì |
|---|---|---|
| `200` | Đã nhận. Cũng trả 200 cho tin trùng, tin đến sau khi task đã kết thúc, `taskId` không khớp | dừng |
| `400` | Thân không phải JSON | sửa agent; không gửi lại |
| `401` | Thiếu Bearer, token sai, hoặc token hết hạn (hạn chót + 1 giờ) | dừng |
| `404` | `ref` không đúng dạng hoặc không có lượt chạy | dừng |
| `413` | Thân quá 256 KB | rút gọn `metadata`; không gửi lại nguyên văn |
| `5xx` / lỗi mạng | Nền tảng tạm lỗi | thử lại (agent mẫu: 3 lần, giãn cách 1, 3, 5 giây) |

Giải thích:
- **`final: true` chỉ một lần**, ở trạng thái kết thúc. Nền tảng đọc khe `result` (hoặc `error.json`) ngay khi nhận tin này, vì vậy **phải ghi khe trước**.
- `metadata.progress.milestone`: `read_started`, `read_completed` → bước "Đọc tài liệu"; `scoring_started`, `scoring_progress` → bước "Đánh giá" trên trang Chi tiết tiến trình. `stepLabel` hiện nguyên văn trong nhật ký tiến trình, nên viết tiếng Việt, ngắn, không chứa dữ liệu nhạy cảm. Tiến độ là tuỳ chọn.
- `metadata.usage`: số **cộng dồn từ đầu lượt**, không phải số của lần gọi vừa rồi, và không được giảm. Nền tảng giữ ảnh chụp cuối cùng, dùng khi agent chết hoặc bị huỷ trước khi ghi `result` / `error.json`.
- Nền tảng không đọc `metadata` nào khác ngoài `progress` và `usage` (`slotsWritten`, `errorCode` chỉ để đọc log).

### E2 — `PUT` URL ký sẵn: ghi kết quả

```bash
curl -sf -X PUT -H 'Content-Type: application/json' --data-binary @result.json \
  "http://platform:8820/s3/ar-exchange/THU1/1/result?m=PUT&exp=…&sig=…"
curl -sf -X PUT -H 'Content-Type: text/markdown' --data-binary @bao-cao-bieu-mau.md \
  "http://platform:8820/s3/ar-artifacts/THU1/1/artifact-1?m=PUT&exp=…&sig=…"
```

Response `200`, thân rỗng. Thân vượt `maxBytes` của khe bị từ chối.

**Khe `result`** (`ResultDocument`, bắt buộc): mỗi tiêu chí một mục, kèm `usage`. Trích từ lượt ghi lại (2/9 mục):

```json
{
  "jobId": "THU1", "commandId": "100000000000000101", "mode": "review",
  "items": [
    {"criterionCode": "BM-01", "verdict": "pass", "source": "ai_cross_check", "confidence": 0.95, "evidenceGrade": "A",
     "reason": "AI: Đủ nội dung. Luật cũng kết luận đạt.",
     "evidence": [{"docRef": "URD", "location": "dòng 3 · mục \"1. Giới thiệu\" (cấp 2, thuộc \"Tài liệu đặc tả yêu cầu người dùng (URD)\")",
                   "quote": "Liên hệ: [EMAIL], [PHONE]", "citationValid": true}, "…"],
     "redLight": false, "agentVersion": "0.6.0", "criteriaSetVersion": "1.1", "model": "claude-sonnet-5-5",
     "opinions": ["Cách khớp: tiêu đề trùng biểu mẫu — hạng căn cứ A, độ tin cậy 0.95 (suy từ hạng căn cứ, chấm theo luật)",
                  "AI (claude-sonnet-5-5): yes — Đủ nội dung"]},
    {"criterionCode": "BM-02", "verdict": "fail", "source": "ai", "confidence": 0.6, "evidenceGrade": "C",
     "reason": "AI: Chưa nêu phần ngoài phạm vi. Luật kết luận đạt: URD có mục \"2. Phạm vi\" (dòng 4, cấp 2) …",
     "evidence": [{"docRef": "URD", "location": "dòng 5 · mục \"2. Phạm vi\" (…)", "quote": "Hệ thống quản lý hồ sơ một cửa.", "citationValid": true}],
     "redLight": false, "agentVersion": "0.6.0", "criteriaSetVersion": "1.1", "model": "claude-sonnet-5-5",
     "fixSuggestion": "Bổ sung danh sách ngoài phạm vi — Khuyến nghị bởi: AI claude-sonnet-5-5, theo hướng dẫn của Biểu mẫu URD urd-bieu-mau 1.1 (Ban CLGSP)."},
    "… 7 mục còn lại …"
  ],
  "usage": {
    "inputTokens": 100, "outputTokens": 20, "cacheReadTokens": 50, "cacheCreationTokens": 300,
    "calls": 1, "failedCalls": 0, "costUsd": 0, "models": ["claude-sonnet-5-5-20261201"],
    "byModel": [{"model": "claude-sonnet-5-5-20261201", "via": "direct", "providerType": "anthropic_api", "calls": 1, "failedCalls": 0,
                 "inputTokens": 100, "outputTokens": 20, "cacheReadTokens": 50, "cacheCreationTokens": 300,
                 "durationMs": 3, "requestIds": ["msg_1"]}]
  }
}
```

- `verdict`: `pass` / `fail` / `needs_review` / `n_a`. `source`: `rule` / `ai` / `ai_cross_check`. `evidence[].quote` phải là chữ **có thật** trong tài liệu, đã che dữ liệu cá nhân (`[EMAIL]`, `[PHONE]`).
- `usage.byModel` là **đúng số API LLM trả về**, cộng theo model, có `requestIds` để đối soát với hoá đơn nhà cung cấp. Bắt buộc có `requestIds` với `via: direct`. Lượt cách 1 ghi `via: gateway`; khi đó nền tảng còn có số gateway tự đếm để so.

**Khe `artifact-1`** (tuỳ chọn, `display: markdown`): báo cáo người đọc được. Đầu báo cáo trong lượt ghi lại:

```markdown
# Kiểm URD theo biểu mẫu

- Biểu mẫu: biểu mẫu đóng sẵn urd-bieu-mau 1.1
- Kết quả: 5/9 Đạt · 4 Không đạt · 0 Cần người xem
- Nguồn kết luận: luật đối chiếu tiêu đề và nội dung; AI gọi trực tiếp nhà cung cấp (claude-sonnet-5-5, 1 lượt, 100/20 token vào/ra, cache 50 đọc / 300 ghi) …

| Mã | Mục biểu mẫu | Kết luận | Hạng | Tin cậy |
|---|---|---|---|---|
| BM-01 | Giới thiệu | Đạt | A | 0.95 |
| BM-02 | Phạm vi | Không đạt | C | 0.60 |
```

**`error.json`** (`ar.error.v1`, khi lỗi, PUT vào `errorOutput.url`). Lượt ghi lại: agent 0.6.0 nhận lệnh không có `directLlm`:

```json
{
  "schema": "ar.error.v1",
  "errorCode": "invalid_command",
  "messageCode": "AGT-004",
  "stage": "score",
  "retryable": false,
  "deleteOriginal": false,
  "detail": "Lệnh không có directLlm: nền tảng chưa giao khoá API / loại LLM của kết nối AI",
  "userAction": {
    "kind": "contact_admin", "actor": "runner",
    "title": "Chọn kết nối AI có khoá API",
    "detail": "Agent này không dùng LLM gateway: nó tự gọi mô hình AI bằng khoá API và loại LLM của kết nối AI bạn chọn, do nền tảng giao xuống. Chọn kết nối AI loại Anthropic API hoặc Claude CLI có lưu khoá / token rồi chạy lại; nếu chưa có, khai ở Cấu hình AI › Nhà cung cấp AI."
  }
}
```

- `errorCode` quyết định câu nền tảng hiện; `userAction.title` / `detail` được nối sau, thành "… Việc cần làm: Chọn kết nối AI có khoá API — …".
- `retryable: true` thì nền tảng tự gửi lại một lần (`attempt` + 1, `messageId` mới, URL ký sẵn mới; cách 1: G2 phiên cũ rồi G1 phiên `<commandId>-<attempt mới>`).
- Lỗi sau khi đã gọi AI thì thêm `usage`, cùng dạng với khe `result`.

### B4 — cách 1: gọi AI qua LLM gateway (hợp đồng `llm-gateway/v1` 1.1.0, chuẩn API VNPT)

Đặc tả: [`../../llm-gateway/v1/openapi.yaml`](../../llm-gateway/v1/openapi.yaml). Ví dụ minh hoạ theo hợp đồng (CR-01, 11/12/2026; chưa có lượt chạy thật).

```bash
curl -s -X POST "http://ar-llm-gateway:9311/api/v1/messages" \
  -H 'Authorization: Bearer <runToken>' -H 'Content-Type: application/json' \
  -d @llm-request-gw.json
```

`llm-request-gw.json` (trích):

```json
{
  "model": "claude-sonnet-5-5",
  "maxTokens": 8192,
  "system": "Bạn là chuyên gia thẩm định tài liệu URD (đặc tả yêu cầu người dùng). Chấm TẤT CẢ tiêu chí trong <tieu_chi> …",
  "messages": [{"role": "user", "content": [{"type": "text", "cache": true,
                "text": "<tieu_chi>\n- BM-01 | Giới thiệu | …</tieu_chi>\n<tai_lieu>\n…(toàn văn đã che)…\n</tai_lieu>"}]}],
  "outputSchema": {"type": "object", "additionalProperties": false, "required": ["items"],
    "properties": {"items": {"type": "array", "items": {"type": "object", "additionalProperties": false,
      "required": ["code", "meets", "reason", "quote", "suggestion"],
      "properties": {"code": {"type": "string"}, "meets": {"type": "string", "enum": ["yes", "no", "unclear"]},
                     "reason": {"type": "string"}, "quote": {"type": "string"}, "suggestion": {"type": "string"}}}}}},
  "stream": false
}
```

Response `200` (`ApiResponse<MessageResult>`):

```json
{"statusCode": 200, "messageCode": "API-00000", "message": "Thành công", "status": "OK", "transactionId": "7281946283741924",
 "data": {"id": "msg_1", "model": "claude-sonnet-5-5", "stopReason": "end_turn",
          "content": [{"type": "text", "text": "{\"items\": [{\"code\": \"BM-01\", \"meets\": \"yes\", …}, …]}"}],
          "usage": {"inputTokens": 100, "outputTokens": 20, "cacheReadTokens": 0, "cacheCreationTokens": 0}}}
```

Lỗi (ví dụ quá tải, `529` + `Retry-After: 5`):

```json
{"statusCode": 529, "messageCode": "LLMGW-529", "message": "Gateway đang quá tải, thử lại sau", "status": "SITE_IS_OVERLOADED", "transactionId": "7281946283741926"}
```

- Gateway giữ khoá thật, trần chi phí, che dữ liệu (DLP), đếm usage. Agent chỉ có `runToken`, và chỉ được gửi tới đúng `execution.gatewayUrl`.
- Mã lỗi theo `messageCode` (bảng đầy đủ ở hợp đồng): `LLMGW-001` mất phiên · `LLMGW-402` hết trần chi phí (kết nối tính tiền theo dùng) · `LLMGW-431` DLP chặn · `LLMGW-461` gói thuê bao hết hạn mức · `API-00429`, `LLMGW-529` (+ `Retry-After`), `LLMGW-408`, `LLMGW-502`, `LLMGW-504` thử lại có giới hạn · `API-00422`, `LLMGW-400`, `LLMGW-413`, `LLMGW-415` sửa yêu cầu.
- Card khai `wires: [vnpt_llm_v1]`; lệnh có `execution.wire = vnpt_llm_v1`. Agent không dùng tools.

**B4 dạng luồng SSE** — cùng API, `"stream": true`; nên dùng khi `maxTokens` > ~4000:

```bash
curl -sN -X POST "http://ar-llm-gateway:9311/api/v1/messages" \
  -H 'Authorization: Bearer <runToken>' -H 'Content-Type: application/json' \
  -H 'Accept: text/event-stream' -d @llm-request-gw-stream.json      # = llm-request-gw.json với "stream": true
```

Response `200` (`Content-Type: text/event-stream`; mỗi `data:` là một `ApiResponse<T>`, cả luồng chung `transactionId`):

```text
event: message_start
id: 1
data: {"statusCode":200,"messageCode":"API-00000","message":"Thành công","status":"OK","transactionId":"7281946283741925","data":{"id":"msg_1","model":"claude-sonnet-5-5"}}

: ping

event: delta
id: 2
data: {"statusCode":200,"messageCode":"API-00000","message":"Thành công","status":"OK","transactionId":"7281946283741925","data":{"index":0,"text":"{\"items\": [{\"code\": \"BM-01\""}}

event: message_end
id: 3
data: {"statusCode":200,"messageCode":"API-00000","message":"Thành công","status":"OK","transactionId":"7281946283741925","data":{"stopReason":"end_turn","usage":{"inputTokens":100,"outputTokens":20,"cacheReadTokens":0,"cacheCreationTokens":0}}}
```

- Agent ghép `delta.text` theo `index`; số token lấy ở `message_end.data.usage`.
- `: ping` (15 giây một lần khi chưa có dữ liệu) là dòng chú thích: bỏ qua.
- Mỗi luồng kết thúc bằng đúng một `message_end` hoặc một `event: error` (một `ApiResponse` lỗi, ví dụ `LLMGW-504`), rồi đóng: xử lý như mã lỗi tương ứng.
- Lỗi trước khi mở luồng (phiên, kiểm thân, quá tải) trả JSON như REST, không mở luồng.
- Agent ngắt kết nối (task bị huỷ) → gateway huỷ lời gọi nhà cung cấp và tính số token đã dùng tới lúc đó.
- Kết nối `claude_cli`: REST có thể im lặng tới 900 giây — dùng SSE, hoặc đặt thời gian chờ đọc ≥ 960 giây ở agent và ingress (hợp đồng gateway 1.1.0).

### B5 — cách 2: agent tự gọi nhà cung cấp AI

```bash
curl -s -X POST "https://api.anthropic.com/v1/messages" \
  -H 'x-api-key: <khoá API của kết nối AI, mở từ directLlm.credential>' \
  -H 'anthropic-version: 2023-06-01' -H 'Content-Type: application/json' \
  -d @llm-request.json
```

Request theo **API của nhà cung cấp** (ví dụ Anthropic Messages), không phải B4. `llm-request.json` của agent mẫu (trích):

```json
{
  "model": "claude-sonnet-5-5",
  "max_tokens": 8192,
  "system": [{"type": "text", "cache_control": {"type": "ephemeral"},
              "text": "Bạn là chuyên gia thẩm định tài liệu URD (đặc tả yêu cầu người dùng). Chấm TẤT CẢ tiêu chí trong <tieu_chi> …"}],
  "messages": [{"role": "user", "content": "<tieu_chi>\n- BM-01 | Giới thiệu | …</tieu_chi>\n<tai_lieu>\n…(toàn văn đã che)…\n</tai_lieu>"}],
  "output_config": {"format": {"type": "json_schema", "schema": {"type": "object", "required": ["items"], "properties": {"items": {"type": "array"}}}}}
}
```

Response `200` là số thật của nhà cung cấp, có model id đầy đủ và token cache:

```json
{"id": "msg_1", "type": "message", "stop_reason": "end_turn", "model": "claude-sonnet-5-5-20261201",
 "content": [{"type": "text", "text": "{\"items\": [{\"code\": \"BM-01\", \"meets\": \"yes\", …}, …]}"}],
 "usage": {"input_tokens": 100, "output_tokens": 20, "cache_creation_input_tokens": 300, "cache_read_input_tokens": 50}}
```

- **Khoá là khoá của kết nối AI người chạy tạo ở Cấu hình AI**, nền tảng giao trong phong bì; agent không có khoá AI riêng. Không log, không ghi đĩa, không đưa khoá vào prompt hay đầu ra; xoá bản rõ ngay sau lượt.
- Agent tự giữ trần chi phí (`limits.costCapUsd`) và tự che dữ liệu, vì không có gateway chặn hộ.
- Từ `usage` của response, agent cộng vào `byModel` (model thật `claude-sonnet-5-5-20261201`, `requestIds: ["msg_1"]`), rồi báo ở P3 (`metadata.usage`), ở khe `result` và ở `error.json`.
- Nhà cung cấp trả `401` / `403` thì báo `provider_not_allowed` (`AGT-003`, `userAction` "Kiểm tra khoá API của kết nối AI").
- **Claude CLI** (`providerType: claude_cli`): không có `baseUrl`. Agent chạy `claude -p --output-format json --tools "" --strict-mcp-config --no-session-persistence --json-schema … --system-prompt … --model …`, prompt qua stdin, token đặt vào `CLAUDE_CODE_OAUTH_TOKEN` (`sk-ant-oat…`) hoặc `ANTHROPIC_API_KEY` của tiến trình con. Usage lấy từ `usage` / `modelUsage` của kết quả CLI; `requestIds` = `session_id`.

---

## 5. Tự chạy lại các ví dụ

- Toàn bộ chuỗi trên chạy trong bộ kiểm thử của agent mẫu: `agent-urd-sample/tests/test_agent.py`. Ở đó S3, webhook, gateway và nhà cung cấp là server giả; mọi request được kiểm theo `a2a.schema.json`.
- Thử một agent đang chạy: dùng A0, A1, rồi A3 với id không tồn tại (thử khoá). A2 cần URL ký sẵn thật, nên chạy qua nền tảng (form Chạy agent), không gửi tay.
- Kiểm một lệnh / kết quả tự viết theo hợp đồng: validate với `$defs/JsonRpcRequest`, `$defs/StatusUpdateEvent`, `$defs/ResultDocument`, `$defs/ErrorDocument` trong [a2a.schema.json](a2a.schema.json).
