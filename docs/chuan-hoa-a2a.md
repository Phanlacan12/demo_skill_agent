# Chuẩn hoá skillops theo hợp đồng A2A: BE chỉ thấy một agent

[← README](../README.md)

Tài liệu này phân tích khoảng cách giữa `skillops` và hợp đồng tích hợp agent của nền tảng Agent Review. Sau đó nó
chốt cách để BE nhìn một skill do skillops triển khai như **một agent duy nhất**, kèm lộ trình sửa. Dành cho **người
sửa thư viện skillops** và **người deploy**.

| | |
|---|---|
| Hợp đồng đối chiếu | `agent-a2a/v1` **1.10.0** (`urn:agent-review:review:v1`): [`template_a2a/agent-a2a/v1/`](../template_a2a/agent-a2a/v1/) |
| Agent mẫu (cách BE nhìn một agent) | `agent-urd-sample` 0.6.x: [`template_a2a/agent-urd-sample/`](../template_a2a/agent-urd-sample/) |
| skillops đối chiếu | nhánh `new_langgraph_a2a`, commit `7e36555` |

**Mục lục:** [1. Quyết định](#1-quyết-định) · [2. Mặt tiền một agent](#2-mặt-tiền-một-agent) ·
[3. Khoảng cách](#3-khoảng-cách-skillops--hợp-đồng-a2a) · [4. Hướng chuẩn hoá](#4-hướng-chuẩn-hoá) ·
[5. Lộ trình](#5-lộ-trình) · [6. Rủi ro](#6-rủi-ro)

---

## 1. Quyết định

| # | Quyết định | Hệ quả |
|---|---|---|
| Q1 | **BE gọi skillops đúng như gọi `agent-urd-sample`**: A2A JSON-RPC theo hợp đồng 1.10.0 | Không cần sửa hợp đồng; BE không phải viết gì riêng cho skillops |
| Q2 | **Gateway của project là mặt tiền của agent**: card, health, xác thực và `/a2a` đều ở gateway; gateway tra Redis để chọn bản build phía sau | Blue-green, canary, rollback, bản nào giữ task nào đều là việc nội bộ |
| Q3 | **LLM chỉ dùng cách 2 `direct`** | Card khai `llmAccess.modes: [direct]`, `providerTypes: [anthropic_api, claude_cli]` |
| Q4 | **Thay hẳn REST `/v1/invoke` bằng A2A** | Bỏ `SkillAPI` kiểu một câu text, `classify_api.py` |

---

## 2. Mặt tiền một agent

### 2.1. BE quan sát được những gì

BE tiếp xúc với một agent qua 8 điểm. Dù phía sau gateway có bao nhiêu tiến trình, cả 8 điểm phải trông như của một
agent:

| # | BE quan sát | Bất biến skillops phải giữ | Ai giữ |
|---|---|---|---|
| I1 | **Card** (A1) tại một URL | Một card cho mỗi `agentCode@agentVersion`, `supportedInterfaces.url` = địa chỉ gateway. Mọi bản build phía sau có **cùng phần khai báo** (`declaration_digest`) | Gateway tự trả card (lưu trong Redis lúc deploy), **không proxy** xuống bản build. `deploy` từ chối bản lệch khai báo |
| I2 | **`/health`** (A0) `{status:"UP"}` | UP khi còn ít nhất một bản sẵn sàng nhận task mới | Gateway |
| I3 | **Xác thực** `X-API-Key` (sai: 401 + `-32001`) | Một bộ khoá cho agent (nhận 2 khoá khi xoay); mọi bản cho cùng kết quả | Gateway kiểm trước rồi chuyển tiếp header; deployment kiểm lại |
| I4 | **SendMessage idempotent** theo `messageId` | Gửi lại cùng `messageId` luôn trả **cùng task**, kể cả khi đang đổi bản | Gateway: Redis `msg:<messageId>` → `deploy_id` |
| I5 | **GetTask / CancelTask** nhất quán | Mọi thao tác trên một task về đúng tiến trình giữ task; task đã giao **không bao giờ đổi tiến trình** | Gateway: Redis `task:<taskId>` → `deploy_id` |
| I6 | **Sức chứa** `maxActiveTasks`, `-32005` | Card khai sức chứa N; nền tảng giao song song ≤ min(`RUN_CONCURRENCY`, N). Mỗi bản build nhận tối đa N, nên bản nào cũng gánh được toàn bộ khi nhận 100% | Project: `a2a.max_active_tasks` = N cho cả card lẫn từng deployment |
| I7 | **Khoá AI** `directLlm.credential`, mã hoá cho khoá công khai trong card | Mọi bản mở được phong bì | Mọi deployment dùng chung khoá bí mật (secret của project) |
| I8 | **Lỗi giao thức** | Gateway chỉ trả mã của hợp đồng, không lộ 404/502 kiểu proxy | Gateway đổi sự cố nội bộ thành mã hợp đồng ([2.2](#22-sự-cố-nội-bộ--mã-hợp-đồng)) |

Callback P3, tải/ghi qua URL ký sẵn (E1/E2) và gọi LLM (B5) đi thẳng từ deployment ra. BE xác thực chúng bằng token
của task và URL ký sẵn, không bằng địa chỉ gửi, nên tiến trình nào gửi cũng như nhau.

```mermaid
flowchart LR
    BE["BE nền tảng"] -->|"A0 / A1 / A2–A4 JSON-RPC<br/>http://gw/doi-soat-yeu-cau/1.0.0/"| GW
    subgraph SK["skillops: project P (nội bộ, BE không thấy)"]
        GW["Gateway = mặt tiền của agent<br/>card, health, xác thực,<br/>affinity msg: / task:"]
        R[("Redis: card, routing theo nhóm<br/>skill@agentVersion, task: / msg:,<br/>heartbeat + số task")]
        GW <--> R
        GW --> D1["build v2 (stable)<br/>ghim version + digest"]
        GW -->|"canary x% task mới"| D2["build v3 (canary)"]
    end
    D1 & D2 -->|"P3 callback, E1/E2, B5"| BE
```

### 2.2. Sự cố nội bộ → mã hợp đồng

| Sự cố trong skillops | BE nhận | Nghĩa theo hợp đồng |
|---|---|---|
| Không có bản nào sẵn sàng, hoặc bản được chọn đang đủ tải | `-32005` | Bận: nền tảng xếp hàng lại, lùi thời gian (1.8.0) |
| Không nối được bản được chọn cho task **mới** | Thử bản stable một lần (an toàn vì chưa gửi được); vẫn hỏng thì `-32005` | — |
| `GetTask`/`CancelTask` mà bản giữ task đã chết, hoặc không có `task:` | `-32001` | Agent mất task: nền tảng giao lại (1.8.0) |
| `SendMessage` sai `agentCode@agentVersion` | `-32602` | Như agent mẫu |
| Redis lỗi | Task mới: dùng routing đọc lần cuối. Task cũ: `-32001` | Như trên |

### 2.3. Đổi phiên bản: lúc nào BE thấy, lúc nào không

| Thay đổi | BE thấy gì | Cách skillops xử lý |
|---|---|---|
| Sửa skill (SKILL.md, script, prompt), **khai báo không đổi** | **Không thấy gì**: cùng `agentVersion` | Version MLflow mới, blue-green / canary nội bộ. Kết quả ghi `promptVersion = <skill>@<version MLflow>`, `promptHash = digest` để truy vết |
| Đổi **khai báo** (inputs, options, outputs…) | Một `agentVersion` mới, đúng như hợp đồng yêu cầu | Người deploy tăng `a2a.agent_version`, BE "Đọc lại khai báo". Mỗi `agentVersion` là một **nhóm định tuyến** riêng, có **địa chỉ riêng** (hợp đồng: mỗi phiên bản một địa chỉ). Nhóm cũ vẫn chạy tới khi `undeploy` |

**Địa chỉ BE đăng ký:** `http://<gateway>/<skill>/<agentVersion>/`; A0, A1 và `/a2a` nằm dưới địa chỉ này. `/<skill>/`
là bí danh trỏ tới `agentVersion` hiện hành của project, dùng khi thử bằng tay.

### 2.4. Hai tầng version

| Tầng | Định danh | Ai quyết | Đổi khi nào |
|---|---|---|---|
| Agent (BE thấy) | `agentCode@agentVersion` | Người deploy, trong file project (`skills.<n>.a2a`) | Khi phần khai báo của card đổi |
| Bản build (nội bộ) | Version MLflow + digest | Người phát triển skill (register / promote) | Mỗi lần sửa skill |

Phần khai báo của card nằm trong skill (`a2a/agent-card.yaml`), được register và digest cùng skill. File ghi đủ trường
như card của agent mẫu, gồm `version`, `agentCode`, `agentVersion` khớp nhau (`check_declaration` kiểm lúc register). Lúc
deploy, định danh lấy từ project và thay vào card (`AgentCard.compose`). Mọi deployment trong một nhóm công bố **cùng** định danh
với gateway, nên gateway chuyển lệnh xuống nguyên trạng.

---

## 3. Khoảng cách: skillops ↔ hợp đồng A2A

**Chặn** = không tích hợp được nếu chưa sửa; **Lớn** = tích hợp được nhưng sai chuẩn hoặc không an toàn;
**Nhỏ** = sửa cục bộ.

| # | Hạng mục | skillops trước khi sửa | Chuẩn A2A v1 (template) | Mức |
|---|---|---|---|---|
| G1 | Giao thức | REST `POST /v1/invoke` đồng bộ ([`skillops/api.py`](../skillops/api.py)) | A1 card, A0 `/health` `{status:"UP"}`, A2–A4 JSON-RPC `POST /a2a`, `X-API-Key`, trần `maxRequestBytes` | Chặn |
| G2 | Mô hình chạy | Đồng bộ: một request, một câu trả lời | Trả `Task` ngay, chạy nền, callback `statusUpdate` (WORKING + progress + usage → COMPLETED/FAILED/CANCELED); `messageId` lặp trả task cũ; `-32005`; huỷ giữa chừng | Chặn |
| G3 | Đầu vào | Một chuỗi `text` | `ar.run.v1`: tệp qua URL ký sẵn (sha256 + cỡ), kho mã (`archiveV2` tar.gz/zip hoặc PAT), `options`, `knowledge`, `limits.deadline` | Chặn |
| G4 | Đầu ra | `{output, raw, valid_json, skill_version}` | Khe `result` = `ResultDocument`, `artifact-*`; lỗi = `ErrorDocument` (+`userAction`, `usage`) | Chặn |
| G5 | LLM | Model cố định lúc nạp skill | Model và khoá **theo từng lượt** (`directLlm`, phong bì `RSA-OAEP-256+A256GCM`); thiếu → `AGT-004`, khoá sai → `AGT-003` | Chặn |
| G6 | Usage | Chỉ ghi lên MLflow | `usage.byModel[]` có `requestIds`, `durationMs`, `failedCalls`; kèm mọi callback và `error.json` | Chặn |
| G7 | Định danh | Version MLflow | `agentCode@agentVersion` trong card; đổi card phải tăng version | Chặn |
| G8 | Định tuyến | Proxy mù `/<skill>/…`, chia % cho **từng request** ([`deploy/gateway.py`](../skillops/deploy/gateway.py)) | Mặt tiền một agent: chiến lược chỉ áp cho task mới; task cũ có affinity (I4, I5); card và health trả tại gateway (I1, I2) | Chặn |
| G9 | Drain khi đổi bản | Đếm request HTTP đang chạy | Đếm **task đang chạy** (task chạy nền sau khi HTTP đã trả), có thể tới `limits.deadline` | Chặn |
| G10 | Health | Không có `status` | `{status:"UP"}` bắt buộc | Nhỏ |
| G11 | Smoke khi deploy | POST câu text | `SendMessage` lệnh mẫu qua nền tảng giả, chờ COMPLETED, kiểm schema | Lớn |
| G12 | Eval | `invoke(text)` | Chạy đúng đường prod: lệnh mẫu → `ResultDocument` → chấm verdict theo tiêu chí | Lớn |
| G13 | An toàn I/O | Sandbox script | Trần cỡ theo ô input, sha256, giải nén phòng thủ (`INPUT-004`), PAT không lộ, che dữ liệu, nhãn MẬT | Lớn |
| G14 | Khoá gọi agent | Không có | Khoá riêng mỗi `agentCode@agentVersion`, ≥ 32 ký tự, so thời gian hằng, nhận 2 khoá khi xoay | Lớn |

**Giữ nguyên:** MLflow Skill Registry + kiểm digest, eval → gate → promote, Redis state, launcher, chiến lược
bluegreen/canary (chỉ đổi phạm vi áp dụng sang task mới), sandbox `SkillScriptBackend`, `ClaudeCliChatModel` (đã tắt
tool có sẵn, đúng yêu cầu "không công cụ, không MCP" của `claude_cli`).

---

## 4. Hướng chuẩn hoá

- **H1. Lớp giao thức nằm trong thư viện** (`skillops/a2a/`). Người viết skill không viết dòng JSON-RPC nào.
- **H2. Hợp đồng là dữ liệu có version.** Gói kèm `a2a.schema.json` 1.10.0. Card, kết quả, lỗi và callback được kiểm
  theo schema; trong test và smoke, sai schema là chặn.
- **H3. Hai tầng version** ([2.4](#24-hai-tầng-version)).
- **H4. Agent nhận lệnh, không nhận text.** Hook duy nhất `review(ctx) -> ReviewResult`. Phần còn lại là FINAL do
  skillops lo: tải/giải nén, progress, huỷ, usage, dựng `ResultDocument`/`ErrorDocument`, kiểm schema, ghi khe.
- **H5. LLM theo lượt, chỉ direct.** Chat model dựng từ `directLlm` của từng lệnh. Model lúc eval chỉ dùng cho eval;
  model thật được ghi vào `ItemResult.model`.
- **H6. Gateway là mặt tiền** ([mục 2](#2-mặt-tiền-một-agent)).
- **H7. Eval = chạy thật trên nền tảng giả.** Smoke khi deploy dùng lại cùng bộ nền tảng giả.
- **H8. Truy vết bản build** qua `promptVersion` / `promptHash`.

---

## 5. Lộ trình

| Pha | Nội dung | Trạng thái |
|---|---|---|
| 0 | Tài liệu này | Xong |
| 1 | `skillops/a2a/`: schema, card, lệnh, lõi task, JSON-RPC, I/O, lỗi, usage, phong bì | Xong |
| 2 | `review(ctx)` + `TaskExecutor` (`skillops/a2a/runtime.py`); app deployment A2A (`skillops/a2a/factory.py`) thay `skillops/api.py` (đã xoá) | Xong |
| 3 | LLM direct theo lượt (`skillops/a2a/llm.py`): `anthropic_api`, `claude_cli` (token chỉ vào tiến trình con), usage theo lần gọi, AGT-003 / AGT-004 | Xong |
| 4 | Khai báo card trong skill (`a2a/agent-card.yaml`, tag `declaration_digest` lúc register); khối `skills.<n>.a2a` và `gateway.public_url` trong project | Xong |
| 5 | Gateway mặt tiền (`skillops/deploy/facade.py`): card / health / xác thực ở gateway, affinity `msg:` / `task:`, nhóm `skill@agentVersion`, drain theo task + `reap` | Xong |
| 6 | Nền tảng giả + lệnh mẫu (`skillops/a2a/testing.py`), smoke khi deploy (`skillops/a2a/smoke.py`), `eval.mode: a2a` + scorer `verdict_accuracy`, `a2a_result_valid` | Xong |
| 7 | Chuyển hai ví dụ (thêm `a2a/agent-card.yaml`, `review(ctx)`), gỡ `predict` / `invoke(text)`, cập nhật README / `ship-len-prod.md` | Chưa làm. Skill đầu tiên chạy thật theo `review(ctx)`: [`examples/tham-dinh-urd`](../examples/tham-dinh-urd) |

**Khác kế hoạch (có chủ đích):**

- **Drain không chặn lệnh `deploy` hàng giờ.** Hết `drain_timeout_s` mà bản cũ còn task: để bản cũ ở
  `DRAINING` (vẫn trả lời GetTask / CancelTask, không nhận task mới). Lần `deploy` / `status` sau tự tắt các bản
  `DRAINING` đã hết task (`reap`); `undeploy` tắt ngay.
- **Đánh giá canary chỉ đếm lỗi giao thức / 5xx ở gateway**, không đếm task FAILED: FAILED gồm cả lỗi do người
  dùng (sai tệp, thiếu kết nối AI), đếm vào sẽ rút canary oan.
- **Smoke không có `smoke_commands`** thì chỉ kiểm `/health` + card (kèm cảnh báo). Lệnh mẫu có thể mang
  `direct_llm` (khoá đọc từ biến môi trường) để chạy thử cả LLM.
- `predict` / `invoke(text)` vẫn còn để `eval.mode: text` và hai ví dụ chạy được tới Pha 7. Skill chưa có
  `a2a/agent-card.yaml` vẫn register / eval được (cảnh báo) nhưng **không deploy được** thành agent A2A.

**Thử nhanh một agent (người viết skill):** `skillops --config skillops.yaml serve` dựng agent A2A dev
(`agentVersion 0.0.0-dev`, khoá tạm in ra log, LLM = model của agent); gọi theo
[`vi-du-api-curl.md`](../template_a2a/agent-a2a/v1/vi-du-api-curl.md).

**Cách kiểm "BE chỉ thấy một agent":** bộ kiểm [`skillops/a2a/conformance.py`](../skillops/a2a/conformance.py) đóng vai
BE, chỉ nhận URL gốc + khoá + một lệnh mẫu (A0–A4, E1, E2, P3, B5, bảng mã lỗi). `tests/test_a2a_conformance.py` chạy nó
vào `agent-urd-sample`, một tiến trình agent, và gateway skillops đang canary: cả ba phải qua như nhau.

---

## 6. Rủi ro

| Rủi ro | Ảnh hưởng | Cách xử lý |
|---|---|---|
| Task dài giữ bản cũ sống lâu sau khi đổi bản | Tốn tài nguyên; rollback chỉ có hiệu lực với task mới | Trạng thái `draining`; `status` hiện số task còn lại |
| Deployment chết, hoặc Redis mất, làm mất task trong bộ nhớ / affinity | `GetTask` trả `-32001`, nền tảng coi như mất task và giao lại | Chấp nhận trong v1, đúng hợp đồng 1.8.0. Về sau có thể lưu trạng thái task vào Redis |
| Model của kết nối AI khác model đã eval | Chất lượng khác điều kiện đã qua gate | Cảnh báo trong log; về sau có thể chặn bằng danh sách model đã eval |
| `phan-loai-van-ban` không phải bài thẩm định theo checklist | Phải ép sang `ResultDocument` | Một tiêu chí `PL-01`, hoặc bỏ ví dụ |
