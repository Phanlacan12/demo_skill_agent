# Agent A2A `agent-phan-loai-van-ban`

Agent tích hợp skill `phan-loai-van-ban` (quản lý trên MLflow Skill Registry) vào nền tảng **Agent Review**, theo
hợp đồng **A2A 1.0, extension `urn:agent-review:review:v1`, bản 1.8.0**. Bản chép schema của hợp đồng nằm ở
[contract/a2a.schema.json](contract/a2a.schema.json).

**Gọi LLM: cách 2 (`direct`, API B5).** Agent tự gọi Anthropic Messages API bằng khoá của kết nối AI người chạy chọn.
Nền tảng mã hoá khoá đó cho khoá công khai RSA của agent và giao trong `directLlm.credential`. Agent **không dùng LLM
gateway** (B4): card không khai `wires`, và lệnh mang `execution` bị từ chối. Có một lý do kỹ thuật cho lựa chọn này:
deepagents cần gọi tool (`read_file`, `execute`) để chạy script của skill, trong khi gateway cấm `tools`.

## 1. Từ skill đến agent trên nền tảng

```
skills/vN/…  ──register/eval/promote──▶  skills:/phan-loai-van-ban/N @prod
                                           │ python pipeline.py package --version N
                                           ▼
                agent/build/  (skill/ + skill.lock.json + agent-card.yaml, card đã kiểm schema)
                                           │ make agent-image V=N
                                           ▼
                image agent-phan-loai-van-ban:1.N.0  ──▶  k8s / compose  ──▶  đăng ký trên web
```

- `agentVersion = 1.<N>.0`, với N là version skill trong Skill Registry. Đổi code agent hoặc khoá RSA mà không đổi
  skill thì tăng PATCH (`1.N.1`), vì card đổi thì agentVersion phải đổi.
- `package` chỉ nhận bản đã promote (alias `@prod` hoặc tag `stage=prod`). Lệnh gắn tag `agent_version` /
  `agent_image` lên version trong MLflow để truy ngược từ kho skill sang image.
- Image không gọi MLflow và không có mlflow, boto3 hay pandas. Skill nằm sẵn trong image, đúng bản đã chấm điểm.

## 2. Đối chiếu hợp đồng

| API | Cài ở | Ghi chú |
|---|---|---|
| A1 `GET /.well-known/agent-card.json` | `skillops/a2a/protocol.py` | card từ `build/agent-card.yaml`. Lúc chạy agent điền `url` và khoá công khai |
| A0 `GET /health` | `protocol.py` | `{"status":"UP"}` |
| A2 `SendMessage` | `protocol.py` | trả `SUBMITTED` ngay; idempotent theo `messageId`; `-32602` khi sai agentCode/Version; `-32005` khi bận; 413 khi thân quá lớn |
| A3 `GetTask` / A4 `CancelTask` | `protocol.py` | id lạ → HTTP 200 + `-32001`; sai khoá → 401; nhận 2 khoá (`AR_API_KEY`, `AR_API_KEY_NEXT`) |
| P3 webhook | `infrastructure.PushNotifier` | `WORKING` + `progress` + **usage cộng dồn** sau mỗi văn bản; kết thúc `final: true` |
| E1 GET URL ký sẵn | `infrastructure.PresignedObjectIO` | đọc theo luồng; kiểm `sizeBytes` + `sha256` (`INPUT-002`); URL hết hạn → `INPUT-003` retryable |
| E2 PUT URL ký sẵn | `application.ClassifyDocs._write` | `result` (ResultDocument) và `artifact-1` (markdown) ghi **trước** P3 final; lỗi → `error.json` |
| B5 Anthropic API | `skillops/a2a/llm.py` | mở phong bì (kiểm keyId / commandId / agentCode / agentVersion / exp); model trong `modelAllowlist`; `max_tokens ≤ maxOutputTokens` |

Nghĩa vụ agent tự giữ khi dùng cách direct:
- **Che dữ liệu** (`masking.by: agent`): email và số điện thoại được che trước khi gửi AI và trước khi trích dẫn
  ([skillops/masking.py](../skillops/masking.py)).
- **Văn bản mật:** văn bản mang dấu MẬT / TỐI MẬT / TUYỆT MẬT không được gửi AI. Agent báo `secret_document`,
  `deleteOriginal: true`.
- **Báo usage** ([skillops/usage.py](../skillops/usage.py)): báo đúng số API trả về, `inputTokens` không gồm cache,
  `byModel[].requestIds` (`msg_…`), lần gọi lỗi tính vào `failedCalls`. Gửi ở `result`, `error.json` và mọi callback
  `WORKING`.
- **Hạn chót và trần chi phí:** khi còn dưới 60 giây tới `limits.deadline`, hoặc đã chạm `limits.costCapUsd`
  (cần `AI_PRICES_JSON`), agent ngừng hỏi AI và đánh dấu các văn bản còn lại `not_evaluated`.
- **Thử lại:** khi nhà cung cấp lỗi tạm thời (429, 5xx, 529), agent chờ theo `retry-after` rồi thử lại tối đa 2 lần.
  Lỗi 401/403 thì báo `provider_not_allowed`.
- **Không log** khoá AI, `X-API-Key`, token webhook, URL ký sẵn hay chữ của tài liệu. `LANGSMITH_TRACING` bị ép tắt.

Cách ghép kết quả phân loại vào hợp đồng (vốn chấm theo tiêu chí):
- Mỗi văn bản là một `ItemResult` (`PLVB-01`, `PLVB-02`…).
- `pass` (hạng A, 0.95): agent tự kiểm thấy từ khoá định tuyến trong văn bản.
- `needs_human` (hạng C, 0.5): AI trả đơn vị mặc định, đơn vị ngoài bảng định tuyến, hoặc kết quả không phải JSON.
- Không có văn bản nào: một item `not_reviewed` với `missingInputs: [van-ban]`.

## 3. Chạy

Biến môi trường (chi tiết ở đầu [app.py](app.py)):

| Biến | Bắt buộc | Ý nghĩa |
|---|---|---|
| `AR_API_KEY` | ✔ | khoá X-API-Key của phiên bản (`python -c 'import secrets;print(secrets.token_urlsafe(32))'`) |
| `AR_API_KEY_NEXT` | | khoá sắp dùng, dùng khi đổi khoá |
| `AGENT_PUBLIC_URL` | ✔ | vd `http://agent-phan-loai-van-ban-1-3-0:8080` |
| `AGENT_LLM_PRIVATE_KEY_FILE` | ✔ | khoá RSA bí mật ≥ 3072 bit; thiếu thì agent không khởi động |
| `AI_TIMEOUT_S`, `AI_MAX_OUTPUT_TOKENS`, `AI_MAX_INPUT_CHARS`, `AI_MAX_STEPS` | | giới hạn mỗi lời gọi / văn bản |
| `AI_PRICES_JSON` | | bảng giá USD / triệu token, để giữ `costCapUsd` |

Sinh khoá RSA (một lần, cất vào Secret, **không commit**; `*.pem` đã nằm trong `.gitignore`):

```bash
python -c "from skillops.a2a.llm_envelope import generate_keypair as g; open('agent-llm.pem','wb').write(g(3072)[0])"
```

Chạy image với root chỉ đọc, như trên cụm:

```bash
make agent-image V=3
docker run --rm --read-only --tmpfs /tmp --cap-drop ALL -p 8080:8080 \
  -e AR_API_KEY=… -e AGENT_PUBLIC_URL=http://localhost:8080 \
  -e AGENT_LLM_PRIVATE_KEY_FILE=/run/secrets/agent-llm.pem -v "$PWD/agent-llm.pem:/run/secrets/agent-llm.pem:ro" \
  agent-phan-loai-van-ban:1.3.0
curl localhost:8080/health
curl localhost:8080/.well-known/agent-card.json
```

Triển khai trên cụm thử nghiệm: [nen-tang/k8s-agent-review-test.yaml](nen-tang/k8s-agent-review-test.yaml). Chạy
đúng 1 bản (replica), vì task giữ trong bộ nhớ.

## 4. Điều kiện phía nền tảng

Card chỉ khai `[direct]`. Thiếu một trong các điều kiện sau thì mọi lượt chạy báo `invalid_command` / `AGT-004`:
1. Nền tảng bật `AR_A2A_DIRECT_LLM=1`.
2. Người chạy có kết nối AI loại `anthropic_api` **có lưu khoá**, và chủ kết nối đã bật "cho phép giao khoá cho
   agent".
3. Khi kích hoạt agent, quản trị agent tích "agent nhận khoá AI" và "agent tự che dữ liệu", rồi gán người phê duyệt.
4. Pod ra được mạng tới `api.anthropic.com`.
5. Đặt hạn mức chi tiêu ở tài khoản Anthropic: cách direct không có trần chi phí của gateway.

Cần hỏi phía nền tảng: `documentType` / `docType` = `VAN_BAN_DEN` đã có trên nền tảng chưa.

## 5. Kiểm thử

```bash
make agent-test     # test agent theo hợp đồng: card, A0–A4, P3, E1, E2, B5, che dữ liệu, usage, không lộ bí mật
make test           # toàn bộ: flake8 + mypy + pytest + pylint
```

[tests/test_a2a_contract.py](../tests/test_a2a_contract.py) chạy agent thật với một server giả đóng ba vai: S3, webhook
của nền tảng và Anthropic API (server này trả `tool_use` để deepagents chạy thật script của skill). Mọi request,
response, callback, `result` và `error.json` đều được kiểm theo `a2a.schema.json`.
