# agent-urd-sample

Agent mẫu theo hợp đồng A2A `agent-a2a/v1` 1.8.0 (`agent-review/nguon/hop-dong/agent-a2a/v1/`) và hợp đồng LLM gateway `llm-gateway/v1` 1.2.0 (`agent-review/nguon/hop-dong/llm-gateway/v1/`): thẩm định **biểu mẫu URD**.

Một image, hai card (chọn bằng biến `AGENT_CARD_FILE`), để nghiệm thu nền tảng chạy đủ hai cách gọi LLM và hai cách giao kho:

| Card | Agent | Gọi LLM | Kho mã | Cần |
|---|---|---|---|---|
| [agent-card.yaml](agent-card.yaml) (mặc định) | `agent-urd-sample` 0.6.0, mã `URDBM` | cách 2 `direct` (agent tự gọi bằng khoá nền tảng giao) | PAT của người chạy (`cloneUrl` + `credential`) | `AGENT_LLM_PRIVATE_KEY_FILE` |
| [agent-card-gateway.yaml](agent-card-gateway.yaml) | `agent-urd-sample-gw` 0.6.1, mã `URDGW` | cách 1 `gateway` (`wires: [vnpt_llm_v1]`, B4 bằng `runToken`) | bản chụp (`archiveV2`), hoặc PAT khi nền tảng đặt `AR_REPO_ACCESS=pat` | `LLM_GATEWAY_URL` = đúng từng ký tự `AR_GATEWAY_RUN_URL` của nền tảng (cụm thử: `http://llm-gateway:9311`) |

Hai card là hai agent (khác `agentCode`), đăng ký song song được; đổi card không đổi code.

- **Khai báo:** Agent Card nằm trong [agent-card.yaml](agent-card.yaml), biểu mẫu trong [bieu-mau-urd.yaml](bieu-mau-urd.yaml). Đổi khai báo hay biểu mẫu thì sửa YAML, không sửa code.
- **Chấm:** đối chiếu từng mục của biểu mẫu với cấu trúc mục của URD (hoặc với biểu mẫu tải lên ở ô `bieu-mau`). Luật kiểm đủ mục, AI đối chiếu nội dung mục với hướng dẫn của biểu mẫu.

  | Trường hợp | Kết luận | Hạng căn cứ | Độ tin cậy |
  |---|---|---|---|
  | Tiêu đề trùng biểu mẫu, có nội dung | Đạt | A | 0.95 |
  | Tiêu đề khớp tên gọi khác, có nội dung | Đạt | B | 0.85 |
  | Có tiêu đề nhưng không có nội dung | Không đạt | B | 0.90 |
  | Không có mục riêng, thân văn bản có nhắc tới | Cần người xem | C | 0.50 |
  | Không có mục, cũng không nhắc tới | Không đạt | A | 0.90 |

  Độ tin cậy suy ra từ hạng căn cứ, theo đúng hợp đồng A2A v1; agent không tự cho điểm.
- **Mỗi tiêu chí trả về:**
  - `reason`: lý do;
  - `source`: nguồn kết luận (`rule`);
  - `evidence`: vị trí (dòng hoặc đoạn, mục, cấp, mục cha) kèm trích dẫn tiêu đề và nội dung, đã che dữ liệu cá nhân;
  - `evidenceGrade` và `confidence`;
  - `fixSuggestion`: cách sửa theo `guidance` của biểu mẫu, ghi "Khuyến nghị bởi: …" lấy từ `recommendedBy`;
  - `opinions`: cách khớp và ý kiến cho người thẩm định.
- **Kho mã (`code`):** chỉ lấy về (bản chụp `archiveV2`, hoặc clone bằng PAT chỉ đọc của người chạy — nền tảng giao theo lượt, hết hiệu lực tại `limits.deadline` — nếu có `cloneUrl`) rồi báo "Lấy kho: … thành công". Agent không chấm mã nguồn.
- **Kết quả:**
  - `result`: ResultDocument (hợp đồng A2A v1);
  - `artifact-1`: báo cáo markdown;
  - khi lỗi: `error.json`, kèm `userAction` nếu người dùng cần làm gì đó, ví dụ thay tệp khi tệp tải lên không phải URD.

## Cách đọc tệp và kho mã (SCM)

Agent không cầm khoá S3 hay khoá SCM. Mọi tệp đều được đọc qua URL ký sẵn mà nền tảng đưa trong `ar.run.v1`. Kho mã được lấy bằng bản chụp, hoặc bằng PAT nếu nền tảng cấp.

### Từ lệnh tới hàm đọc

1. [`send_message`](urd_agent/a2a.py) nhận lệnh `SendMessage`, rồi:
   - lấy `ar.run.v1` ra khỏi data part bằng `_run_part`;
   - so `agentCode`/`agentVersion` với card;
   - tạo `Task(RunCommand(run), PushNotifier(push))` và chạy nền bằng `run_task`.
2. [`RunCommand`](urd_agent/application.py) là lớp bọc để đọc lệnh:
   - `file(key)` trả **tệp đầu tiên** của khe (`urd`, `bieu-mau`), gồm `{fileId, name, format, ref: {url, sha256, sizeBytes}}`;
   - `repositories` trả danh sách kho trong lệnh.
3. `ReviewUrd.execute`:
   - tạo thư mục tạm `urd-*`;
   - gọi `_review`;
   - **luôn xoá** thư mục tạm trong `finally`, kể cả khi lỗi hay bị huỷ.
4. Thứ tự đọc trong `_review`: URD → các kho mã → biểu mẫu.

Hai cổng `ObjectIO.get/put` và `RepoFetcher.fetch` là Protocol khai trong `application.py`. Bản cài nằm ở `infrastructure.py`. [`app.py`](app.py) nối chúng với nhau: `PresignedObjectIO()` → `GitRepoFetcher(objects)` → `ReviewUrd(...)`.

### Tệp agent nhận là tệp nguyên bản

Nền tảng **không chuyển đổi gì** tệp người dùng tải lên. Đã kiểm trong code của platform-full:

- Lúc tạo tiến trình, nền tảng lưu đúng các byte nhận được vào `ar-originals` (`ctx.store.put("ar-originals", key, up.data)` trong `application/runs.py`). `sha256` và `sizeBytes` được tính trên chính các byte đó.
- Khi giao việc, `inputs[].files[].ref.url` là URL GET ký sẵn trỏ đúng tới object đó (`TaskBuilder.inputs` / `ref` trong `application/task_builder.py`).
  - Nền tảng không đổi định dạng (docx vẫn là docx), không trích văn bản, không che dữ liệu.
  - Vì card khai `masking.by: agent`, việc che là của agent.
  - Agent kiểm `sha256` là biết mình đang đọc đúng bản người dùng đã nộp.
- `format` chỉ là nhãn suy ra từ đuôi tệp: đuôi nằm ngoài danh sách của nền tảng, ví dụ `md`, thì nhãn là `zip`, nhưng **byte vẫn nguyên**. Vì vậy `Document.parse` coi mọi định dạng khác `docx` là văn bản.
- `name` (tên tệp gốc) hiện chưa được nền tảng gửi kèm.
- **Kho mã thì khác:** đó không phải tệp người dùng tải lên.
  - `archiveV2` là tar.gz do nền tảng tạo ra đúng commit đã ghim, qua API archive của GitLab, hoặc `git archive` với kho `local://`.
  - Khi có PAT, agent tự clone.

### Đọc tệp (URD, biểu mẫu)

**Tải bytes:** [`PresignedObjectIO.get`](urd_agent/infrastructure.py)
- Gửi `httpx.stream("GET", ref.url)` và đọc từng khúc vào bộ nhớ.
- HTTP khác 200 thì báo `input_invalid`/`INPUT-003`, có thể thử lại vì URL có khi đã hết hạn.
- Vượt `max_bytes` (mặc định 50 MiB) thì dừng giữa chừng và báo `INPUT-002`.
- Tải xong thì so `sha256` với `ref.sha256`; lệch thì báo `INPUT-002`.
- Chiều ghi là `put`: `PUT` lên URL ký sẵn kèm `Content-Type`.

**URD:** `_read_urd`
1. `cmd.file("urd")`. Thiếu tệp thì báo `INPUT-001`, kèm `userAction` `replace_input` (`inputKey: urd`).
2. `Document.parse(objects.get(ref), format)`.
3. `ensure_reviewable()`.

**Tách văn bản:** [`Document.parse`](urd_agent/domain.py)

| `format` | Hàm | Cách tách |
|---|---|---|
| `docx` | `_docx_lines` | Mở zip, đọc `word/document.xml`. Mỗi `<w:p>` là một đoạn: ghép các `<w:t>` rồi `html.unescape`. Style `Heading n`, `TieuDe` hoặc `Title` là tiêu đề cấp n. Zip hỏng thì báo `parse_failed`/`AGT-102`. Vị trí tính theo **đoạn**. |
| định dạng khác (md, txt, và `zip` khi nền tảng gửi thay `.md`) | `_text_lines` | Giải mã UTF-8, tách dòng, bỏ dòng trống. Dòng mở đầu bằng `#` là tiêu đề, số dấu `#` là cấp. Vị trí tính theo **dòng**. |

- Ở cả hai định dạng, dòng đánh số kiểu `2.1 Tên mục` (dưới 150 ký tự) cũng được coi là tiêu đề, cấp bằng số phần của số thứ tự.
- Kết quả là `Document(lines=(Line(no, text, level), …), unit)`, có các hàm:
  - `headings`;
  - `body(h)`: nội dung tới tiêu đề kế tiếp cùng cấp hoặc cấp cao hơn;
  - `parent(h)`;
  - `where(ln)`: sinh vị trí cho trích dẫn, ví dụ `dòng 5 · mục "2. Phạm vi" (cấp 2, thuộc "…")`.

**Kiểm tài liệu:** `ensure_reviewable`
- Nhãn `MẬT`, `TỐI MẬT` hoặc `TUYỆT MẬT` trong 3.000 ký tự đầu thì báo `secret_document`/`MASK-001`, kèm `deleteOriginal: true`.
- Không có chữ "yêu cầu" hay "URD" thì báo `wrong_document_type`/`AGT-101`, kèm `userAction` "Chọn đúng tài liệu URD".

**Biểu mẫu:** `_template`
- Không có tệp `bieu-mau` thì dùng `Template.bundled(bieu-mau-urd.yaml)`.
- Có tệp thì tải và tách giống URD, rồi gọi `Template.from_upload`: mỗi tiêu đề thành một tiêu chí `BM-nn`. Biểu mẫu không có tiêu đề nào thì giữ bản đóng sẵn.
- Biểu mẫu không qua `ensure_reviewable`.

### Đọc kho mã: [`GitRepoFetcher.fetch`](urd_agent/infrastructure.py)

Hàm được gọi cho từng kho trong lệnh. Mỗi kho có dạng `{subsystemCode, scmConnectionId, repositoryPath, commitV2, refV2?, archiveV2? | cloneUrl + credential}`.

1. Đích lấy về là `work/<subsystemCode>`. Ký tự lạ được thay bằng `_` để không thoát ra ngoài thư mục tạm.
2. Chọn cách lấy:
   - **Có `archiveV2`** (card không khai `pat`, hoặc kho `local://`): `_extract`.
     - Tải tar.gz qua `objects.get`, nên vẫn có kiểm sha256 và giới hạn cỡ.
     - Giải nén bằng `tarfile.extractall(filter="data")`, chặn `../`, symlink ra ngoài và tệp thiết bị.
     - Tar hỏng thì báo `INPUT-003`.
   - **Có `cloneUrl`** (card khai `repo.access: [pat]`): `_clone`.
     - Header `Authorization: Basic base64(username|oauth2 : secret)`.
     - `git init -q`.
     - `git -c http.extraHeader=… fetch -q --depth 1 <cloneUrl> <commitV2>`: lấy **đúng commit đã ghim**, có `GIT_TERMINAL_PROMPT=0`, chờ tối đa 600 giây.
     - `git checkout -q FETCH_HEAD`.
     - PAT không nằm trong URL, không ghi vào `.git/config`, không ra log. Lỗi chỉ báo `INPUT-003`, có thể thử lại, không kèm stderr.
   - **Không có cả hai:** báo `INPUT-001`.
3. Đếm số tệp (bỏ `.git`) và trả một câu như `PH1 nhom/order-svc @3f2a9c0: bản chụp thành công, 12 tệp`. Câu này đi vào tiến độ `read_completed` "Lấy kho: …" và vào báo cáo `.md`.
4. **Agent mẫu không chấm mã nguồn.** Thư mục bị xoá khi chạy xong.

### Giới hạn cần biết khi làm agent thật

| Điểm | Ảnh hưởng | Nên sửa |
|---|---|---|
| Chung một giới hạn 50 MiB cho mọi lần tải, kể cả bản chụp kho, trong khi card khai `repo.maxMb: 1024` | Kho lớn hơn 50 MiB bị lỗi `INPUT-002` | Đặt giới hạn theo từng loại đầu vào, hoặc lấy theo `maxMb` của card |
| Tệp và tar nằm trọn trong RAM | Kho lớn tốn bộ nhớ | Ghi luồng ra tệp tạm, băm sha256 dần |
| PAT đi qua tham số dòng lệnh của `git -c` | Ai xem được `ps` trong container thì thấy PAT trong lúc `fetch` | Dùng `GIT_CONFIG_COUNT`/`GIT_CONFIG_KEY_0`/`GIT_CONFIG_VALUE_0`, hoặc credential helper |
| `file(key)` chỉ lấy tệp đầu tiên | Đúng với `maxFiles: 1`. Nhận nhiều tệp thì phải duyệt hết `files` | |
| Định dạng khác `docx` đều đọc như văn bản | PDF hoặc `doc` ra chữ rác | Thêm bộ tách tương ứng nếu card nhận thêm định dạng |
| Dò nhãn MẬT trong 3.000 ký tự đầu | Nhãn đặt cuối tài liệu bị lọt | Tuỳ quy định |

## Luồng gọi LLM

**Card mặc định 0.6.0 không dùng LLM gateway** (bản card gateway: [agent-card-gateway.yaml](agent-card-gateway.yaml), xem đầu tệp). Card khai `llmAccess.modes: [direct]`; agent tự gọi nhà cung cấp bằng kết nối AI nền tảng giao xuống:

| Nền tảng giao trong `directLlm` | Như body mở phiên gateway |
|---|---|
| `credential` | khoá API của kết nối, trong phong bì cho khoá công khai của agent |
| `providerType` | `anthropic_api` hoặc `claude_cli` |
| `model`, `modelAllowlist` | model mặc định và các model của kết nối; agent từ chối model ngoài danh sách |
| `maxOutputTokens` | trần token ra; agent dùng số nhỏ hơn giữa trần này và `AI_MAX_OUTPUT_TOKENS` |
| `baseUrl`, `dataBoundary`, `connectionId` | địa chỉ nhà cung cấp (không có với `claude_cli`), vùng dữ liệu, id kết nối |

- Không nhận được kết nối (lệnh không có `directLlm`, hoặc `directLlm` không có khoá): agent **tự báo lỗi** `invalid_command` / `AGT-004`, kèm `userAction` "Chọn kết nối AI có khoá API". Nền tảng hiện việc cần làm này trong lỗi của tiến trình.
- Lệnh mang `execution` (gateway): agent từ chối, vì 0.6.0 không dùng gateway.
- Khoá sai (nhà cung cấp trả 401/403): `provider_not_allowed` / `AGT-003`, `userAction` "Kiểm tra khoá API của kết nối AI".
- Không dùng đăng nhập riêng (`selfCredential` ngừng dùng từ hợp đồng 1.5.0): kết nối `claude_cli` cũng phải lưu token, nền tảng giao như khoá API.
- Bắt buộc có `AGENT_LLM_PRIVATE_KEY_FILE`; thiếu thì agent không khởi động.
- Có kết nối thì chạy bình thường và báo usage (xem dưới).

Bộ mã giữ cả chế độ `gateway`: card [agent-card-gateway.yaml](agent-card-gateway.yaml) (`agent-urd-sample-gw`, chỉ `gateway`) dùng nó; kiểm thử còn có card kiểu 0.5.0 (`[gateway, direct]`). Hai chế độ chọn theo lệnh, chỉ khác trường dữ liệu (hợp đồng A2A 1.1.0, 1.4.0). Phiên gateway mỗi lần thử một `runToken` (`sessionKey = <commandId>-<attempt>`, llm-gateway 1.1.0) — agent không đọc `sessionKey`, chỉ dùng `runToken` của lệnh.

Usage (hợp đồng 1.3.0): mỗi lần gọi ghi đúng số token API trả về, kèm `requestIds` (id `msg_…`), `durationMs` và số lần lỗi. Sau mỗi lần gọi, agent gửi usage cộng dồn trong callback (`metadata.usage`); nền tảng ghi mọi nguồn vào sổ usage.

Chế độ direct nhận cả `anthropic_api` (gọi Messages API bằng khoá trong phong bì) và `claude_cli` (hợp đồng 1.4.0: agent chạy `claude -p` như gateway, token đặt vào `CLAUDE_CODE_OAUTH_TOKEN` hoặc `ANTHROPIC_API_KEY` của tiến trình con). Image cần có `claude` (xem `Dockerfile.claude-cli`).

Card khai rõ chế độ ở `llmAccess.modes`. Agent không gọi LLM thì khai `modes: [none]` (hợp đồng 1.2.0): nền tảng không bắt người dùng chọn nhà cung cấp AI và lệnh không có `execution` / `directLlm`.

| Chế độ | Lệnh có | Agent gọi | Khoá AI |
|---|---|---|---|
| `gateway` (mặc định) | `execution` (`gatewayUrl`, `runToken`, `wire: vnpt_llm_v1`, `models.default`) | `POST {gatewayUrl}/api/v1/messages` theo `llm-gateway/v1` (thân `maxTokens`, `system`, `messages`, `outputSchema`; trả `ApiResponse<T>` chuẩn VNPT, lỗi theo `messageCode` LLMGW-…), header `Bearer runToken`. Chỉ nhận `gatewayUrl` trùng với `LLM_GATEWAY_URL` | Nằm trong gateway, agent không cầm |
| `direct` | `directLlm` (`providerType`, `model`, `modelAllowlist`, `maxOutputTokens`, `baseUrl`, `credential`) | `anthropic_api`: `POST {baseUrl}/v1/messages` (Messages API của nhà cung cấp), header `x-api-key`; `claude_cli`: chạy `claude -p` | Phong bì `RSA-OAEP-256+A256GCM`, mở bằng khoá bí mật `AGENT_LLM_PRIVATE_KEY_FILE` |

1. Nếu tuỳ chọn `che-do-ai` là `toan-van` (mặc định), agent gửi **toàn văn đã che + mọi tiêu chí trong một lần gọi**, không cắt (`AI_MAX_INPUT_CHARS=0`). Model báo vượt ngữ cảnh, hoặc trả lời hỏng, thì agent chuyển sang hỏi từng mục (`theo-muc`). Câu trả lời là JSON theo schema; agent không dùng stream hay tools.
2. Máy kiểm lại trích dẫn của AI trên văn bản rồi gộp với kết luận của luật:

   | AI trả lời | Trích dẫn có thật | Kết luận | Nguồn |
   |---|---|---|---|
   | đạt | có | Đạt (hạng và độ tin cậy giữ theo luật nếu luật cũng đạt) | `ai_cross_check` / `ai` |
   | chưa đạt | có | Không đạt, hạng C, độ tin cậy 0.6, cách sửa ghi "Khuyến nghị bởi: AI <model>" | `ai` |
   | không chắc, hoặc trích dẫn sai | — | Cần người xem, hạng C, độ tin cậy 0.5 | `ai` |

3. **Usage:** mỗi lần gọi, agent cộng **đúng trường `usage` mà API trả về**, gồm input, output, cache đọc, cache ghi, cùng `model` thật trong câu trả lời. Kết quả nằm ở `ResultDocument.usage.byModel`; nếu lỗi sau khi đã gọi AI thì nằm ở `error.json.usage`. Nền tảng dùng số này để tính usage và chi phí.
4. Chế độ `direct`:
   - Mở phong bì rồi kiểm `keyId`, `commandId`, `agentCode`, `agentVersion` và `exp`; sai thì báo `invalid_command`.
   - Khoá không vào log, prompt hay đầu ra. Bản rõ được xoá ngay sau khi dùng.
   - Thiếu `AGENT_LLM_PRIVATE_KEY_FILE`: card có `gateway` thì chỉ còn `gateway`; card chỉ khai `direct` (0.6.0) thì agent không khởi động.
   - Có biến này thì agent tự điền `keyId` (JWK thumbprint) và `publicKeyJwk` vào card.
5. Xử lý lỗi LLM:

   | Lỗi | Xử lý |
   |---|---|
   | Gateway 401 (mất phiên) | Báo lỗi, cho phép thử lại |
   | Gateway 403 (DLP chặn) | Báo `masking_failed` |
   | Gateway 502 `LLMGW-471` (nhà cung cấp từ chối khoá của kết nối) | Không thử lại, báo `provider_not_allowed` kèm việc cần làm |
   | Nhà cung cấp 401/403 ở chế độ `direct` | Báo `provider_not_allowed` |
   | 402 (hết trần), hoặc 429/5xx sau khi đã thử lại | Ngừng hỏi AI, giữ kết luận của luật, kèm ghi chú |

## Cấu trúc (clean architecture)

Mỗi lớp chỉ phụ thuộc vào lớp nằm trong nó. `tests/test_layers.py` kiểm tra luật này.

| Tệp | Lớp | Nội dung |
|---|---|---|
| `urd_agent/domain.py` | Nghiệp vụ | `Document`, `Template`, `Section`, `Masker`, `judge`, `render_report`, `AgentError`. Không I/O, không framework |
| `urd_agent/application.py` | Use case | `ReviewUrd.execute` điều phối các bước. Cổng `ObjectIO`, `RepoFetcher`, `Progress` khai báo dạng `Protocol` |
| `urd_agent/infrastructure.py` | Hạ tầng | `PresignedObjectIO` (S3), `GitRepoFetcher` (bản chụp hoặc PAT), `PushNotifier` (callback) |
| `urd_agent/a2a.py` | Giao tiếp | Agent Card, JSON-RPC, `Task`, `TaskRegistry` |
| `app.py` | Gốc ghép | Đọc biến môi trường và hai tệp YAML, rồi nối các lớp |

## API

| Đường dẫn | Mục đích |
|---|---|
| `GET /.well-known/agent-card.json` | Card A2A; extension `urn:agent-review:review:v1` chứa khai báo agent (`AgentReviewExtension`) |
| `POST /a2a` | JSON-RPC: `SendMessage` (gửi lặp cùng `messageId` vẫn trả cùng task), `GetTask`, `CancelTask` |
| callback | Agent gửi `statusUpdate` tới `pushNotificationConfig.url` (WORKING kèm progress, rồi COMPLETED/FAILED) |
| `GET /health` | Kiểm tra sống |

Mọi lời gọi `/a2a` phải có header `X-API-Key` khớp biến môi trường `AR_API_KEY`.

## Chạy và kiểm thử

```bash
AR_API_KEY=... AGENT_PUBLIC_URL=http://localhost:8080 AGENT_LLM_PRIVATE_KEY_FILE=/run/secrets/agent-llm.pem uvicorn app:app --port 8080
AGENT_CARD_FILE=agent-card-gateway.yaml AR_API_KEY=... AGENT_PUBLIC_URL=http://localhost:8080 \
  LLM_GATEWAY_URL=http://ar-llm-gateway:9311 uvicorn app:app --port 8080            # bản card gateway (agent-urd-sample-gw)
pip install -r requirements-dev.txt && python -m pytest -q tests   # 27 test: agent chạy thật (S3, webhook, gateway, nhà cung cấp, Claude CLI giả; cả hai card) + luật lớp
docker build -t agent-urd-sample:0.6.0 .                                    # chạy bằng user agent (uid 10001), không phải root
DOCKER_BUILDKIT=0 docker build -f Dockerfile.claude-cli -t agent-urd-sample:0.6.0 .   # thêm Claude CLI cho kết nối claude_cli
```

## Đưa lên platform-full

1. Build image (lệnh ở trên). Trong `deploy/.env`, đặt `A2A_API_KEY`: lab platform-full dùng chung khoá này cho mọi agent (hợp đồng ≥ 1.6.0: nền tảng mới dùng khoá riêng mỗi phiên bản agent).
2. Chạy `docker compose up -d agent-urd-sample-0-3-0 platform dispatcher`. Service và biến `AR_A2A_*` đã có sẵn trong `deploy/docker-compose.yml`.
3. Vào Quản trị agent → Kết nối agent và khai báo engine tĩnh, endpoint `http://agent-urd-sample-0-3-0:8080`. Bấm **Đọc lại khai báo**, nền tảng sẽ tạo agent `URDBM` cho loại tài liệu URD. Sau đó kích hoạt gói.
4. Ở trang Chạy, chọn URDBM, tải tệp URD (.docx hoặc .md) và chọn kho. Kết quả hiện ở bảng tiêu chí; báo cáo phát hành kèm, người phê duyệt có thể bỏ chọn.

Test tích hợp phía nền tảng: `platform-full/app/tests/test_a2a_agent.py`.

## Đưa lên cụm k8s (agent-review-test)

Manifest ở [nen-tang/k8s-agent-review-test.yaml](nen-tang/k8s-agent-review-test.yaml); các lệnh build/push nằm ở phần chú thích đầu tệp.

- **Agent:** chạy bằng uid 10001, root chỉ đọc, `/tmp` là emptyDir. Khoá `AR_API_KEY` lấy từ secret `agent-review-env`, khoá `A2A_API_KEY`.
- **Một bản chạy** (`replicas: 1`): task giữ trong bộ nhớ của pod. Hợp đồng A2A 1.8.0: chạy > 1 bản thì phải dùng chung trạng thái task; `maxActiveTasks: 2` tính cho cả service, nền tảng giao song song tối đa min(`RUN_CONCURRENCY`, 2).
- `AI_TIMEOUT_S` mặc định 960 giây: một lời gọi Claude CLI ở gateway có thể tới 900 giây và B4 REST im lặng suốt thời gian đó (llm-gateway 1.1.0).
- **Nền tảng:**
  - biến `AR_A2A_WEBHOOK_URL` nằm trong ConfigMap `platform-env`;
  - biến `AR_A2A_API_KEY` cũng lấy từ secret `A2A_API_KEY`.
  - Cả hai đã có trong `platform-full/deploy/k8s/10-app.yaml`.
- **Đăng ký:** Quản trị agent → Kết nối agent, rồi kích hoạt. Mỗi phiên bản một địa chỉ:
  - URDBM (tự gọi LLM): `http://agent-urd-sample-0-6-0:8080`, [k8s-agent-review-test-0.6.0.yaml](nen-tang/k8s-agent-review-test-0.6.0.yaml)
  - URDGW (qua LLM gateway): `http://agent-urd-sample-gw-0-6-1:8080`, [k8s-agent-review-test-gw-0.6.1.yaml](nen-tang/k8s-agent-review-test-gw-0.6.1.yaml)
