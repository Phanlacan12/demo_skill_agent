# Luồng ship lên prod

[← README](../README.md)

Dành cho **người deploy / vận hành**, hoặc CI: xét duyệt version đã chấm, đưa lên `@prod`, rồi **deploy skill vào
một project**. Mỗi project có **một gateway riêng**; client gọi gateway của project theo tên skill.

| | |
|---|---|
| Cần cài | `pip install -e ".[api,deploy]"` ([Cài đặt](../README.md#cài-đặt)) |
| Cần chạy | MLflow server và Redis ([Chuẩn bị hạ tầng](#1-chuẩn-bị-hạ-tầng)) |
| Config | **File của project** (do người deploy giữ, [mục 2](#2-project-file-config-và-gateway-riêng)) + `skillops.yaml` của skill (do người phát triển bàn giao) |
| Đầu vào | **Version `n`** đã chấm ([Bàn giao](phat-trien-skill.md#8-bàn-giao-cho-người-deploy)) |
| Ảnh hưởng người dùng | Có, từ lúc gateway của project chuyển traffic sang bản mới |

Alias, status, version là khái niệm của MLflow Skill Registry: xem [MLflow là gì](mlflow.md#4-skill-registry-kho-skill-có-phiên-bản).

```mermaid
flowchart LR
    V["version n<br/>(đã chấm)"] --> P{"skillops promote<br/>--version n"}
    P -->|"đạt gate"| PR["@prod = n"]
    P -->|"trượt"| X["giữ draft, báo người phát triển"]
    PR --> D["skillops --project P deploy<br/>chọn project, bluegreen | canary"]
    D -->|"API mới đạt"| L["gateway của project P<br/>/&lt;skill&gt;/... → API n"]
    D -.->|"không đạt"| K["bản cũ vẫn phục vụ<br/>mã thoát 1"]
    L --> S["skillops status"]
    L -.->|"có vấn đề"| RB["skillops rollback"]
```

**Mục lục:** [1. Chuẩn bị hạ tầng](#1-chuẩn-bị-hạ-tầng) · [2. Project: file config và gateway riêng](#2-project-file-config-và-gateway-riêng) · [3. Xét duyệt: promote](#3-xét-duyệt-promote) · [4. Gateway của project](#4-gateway-của-project) · [5. Deploy skill vào project](#5-deploy-skill-vào-project-blue-green-canary) · [6. Rollback](#6-rollback) · [7. Theo dõi: status](#7-theo-dõi-status) · [8. Gỡ skill khỏi project: undeploy](#8-gỡ-skill-khỏi-project-undeploy) · [9. Chế độ một tiến trình](#9-chế-độ-một-tiến-trình) · [10. Đưa vào CI/CD](#10-đưa-vào-cicd) · [11. Lưu ý khi ra môi trường thật](#11-lưu-ý-khi-ra-môi-trường-thật)

---

## 1. Chuẩn bị hạ tầng

| Thành phần | Dùng để | Trong ví dụ (`docker-compose.yml`) |
|---|---|---|
| MLflow tracking server (`--serve-artifacts`) | Skill Registry, run chấm điểm | `mlflow`, http://localhost:5001 |
| Postgres + kho file S3 | Lưu dữ liệu của MLflow | `postgres`, `minio` (http://localhost:9001) |
| Redis | Trạng thái của các project: skill nào trong project, routing, tiến trình API, heartbeat, khóa | `redis`, `localhost:6379` |
| Máy chạy gateway + API | `skillops gateway`, `skillops deploy` bật tiến trình API trên chính máy này | máy của bạn |

```bash
docker compose up -d
cp .env.example .env          # MLFLOW_TRACKING_URI, MinIO, REDIS_URL, SKILL_MODEL + API key...
```

Máy chạy gateway và API cần: skillops (`[api,deploy]`), **file của project**, **`skillops.yaml` của skill** cùng
module đi kèm (`classify_api.py`, goldset cho smoke test), `.env` trỏ tới MLflow và Redis. **Không cần** thư mục
`skills/`: API tải đúng version từ kho (MLflow kiểm digest). Đổi bản skill, kể cả đổi script, không cần build lại.

## 2. Project: file config và gateway riêng

**Project** là một nhóm skill phục vụ chung sau **một gateway**: mỗi project một file YAML, một cổng gateway. Ví
dụ: `van-thu` (prod, cổng 8000) và `thu-nghiem` (môi trường thử, cổng 8001) trong
[examples/projects](../examples/projects). File project **không liệt kê skill**: skill nào vào project nào là do
lệnh `deploy` chỉ định, nên cùng một skill deploy được vào nhiều project.

```yaml
# examples/projects/van-thu.yaml
project: van-thu                       # tên project (bắt buộc): chữ thường, số, - hoặc _
redis_url: ${REDIS_URL:-redis://localhost:6379/0}
gateway: {host: 0.0.0.0, port: 8000}   # mỗi project một cổng gateway
api_port_range: 8101-8199              # cổng cho các tiến trình API của project (chỉ mở 127.0.0.1)
log_dir: logs                          # log từng tiến trình API, tính theo thư mục chứa file này
rollout:
  strategy: ${ROLLOUT_STRATEGY:-bluegreen}   # bluegreen | canary (--strategy ghi đè)
  canary: {steps: [10, 50, 100], step_interval_s: 30, max_error_rate: 0.05, min_requests: 5}
  health_timeout_s: 120
  smoke_samples: 3
  drain_timeout_s: 30
log: {level: "${LOG_LEVEL:-INFO}", format: "${LOG_FORMAT:-text}"}
```

| Khóa | Mặc định | Nghĩa |
|---|---|---|
| `project` | (bắt buộc) | Tên project: tiền tố của mọi key trong Redis |
| `redis_url` | `redis://localhost:6379/0` | Redis giữ trạng thái của project |
| `gateway.host`, `gateway.port` | `0.0.0.0`, `8000` | Địa chỉ gateway của project |
| `api_port_range` | `8101-8199` | Cổng cho các tiến trình API của project |
| `log_dir` | `logs` | Log của từng tiến trình API |
| `rollout.strategy` | `bluegreen` | `bluegreen` hoặc `canary` |
| `rollout.canary.steps` | `[10, 50, 100]` | % traffic qua bản mới, tăng dần, bước cuối luôn là 100 |
| `rollout.canary.step_interval_s` | `30` | Mỗi bước chờ bao lâu (giây) |
| `rollout.canary.max_error_rate`, `min_requests` | `0.05`, `5` | Ngưỡng lỗi (5xx, không kết nối được) và số request tối thiểu để xét |
| `rollout.health_timeout_s` | `120` | Chờ API mới sẵn sàng |
| `rollout.smoke_samples` | `3` | Số câu đầu của goldset dùng smoke test |
| `rollout.drain_timeout_s` | `30` | Chờ request đang chạy trên bản cũ |

`${VAR}` / `${VAR:-mặc định}` và `.env` được xử lý như `skillops.yaml`. Config được kiểm ngay lúc nạp: thiếu /
sai tên project, mục hoặc khóa lạ, `strategy` lạ, `api_port_range` / `canary.steps` sai dạng đều báo lỗi (mã
thoát 2).

**Nhiều project dùng chung một Redis được**: mọi key có tiền tố `skillops:<project>:`, nên chỉ cần **tên project
khác nhau**. Nếu các gateway chạy cùng một máy thì thêm **`gateway.port` khác nhau** và **`api_port_range` không
chồng nhau** (launcher có thử cổng trước khi dùng, nhưng tách dải giúp dễ quản lý và tránh hai lệnh deploy tranh
cùng cổng).

| Project | Redis | Gateway | Cổng API |
|---|---|---|---|
| `van-thu` | `redis://localhost:6379/0` | `:8000` | `8101-8199` |
| `thu-nghiem` | `redis://localhost:6379/0` (chung) | `:8001` | `8201-8299` |

Lệnh của luồng ship chọn project bằng `--project <file>` (hoặc biến `SKILLOPS_PROJECT`), chọn skill bằng
`--config <skillops.yaml>` (hoặc `SKILLOPS_CONFIG`). Cả hai đặt **trước** tên lệnh.

## 3. Xét duyệt: promote

```bash
skillops --config skillops.yaml promote --version 8
```

`promote` chỉ đụng tới kho (chuyển alias), không cần project. Nó đọc điểm đã chấm ở luồng phát triển và lần lượt
kiểm:

| Kết quả | Dòng log | Mã thoát |
|---|---|---|
| Chưa được chấm (không có tag của metric trong gate, hoặc `eval_run_id` khi gate rỗng) | `ERROR promote.no_eval` | 1 |
| Không đạt gate: giữ `draft`, gắn `stage=rejected` | `WARNING promote.rejected` | 1 |
| Đạt nhưng kém bản đang mang alias theo `compare_metric`: giữ nguyên | `WARNING promote.kept_current` | 1 |
| Đạt: version 8 thành `active`, `stage=prod`, gắn `@prod`; bản cũ thành `deprecated`, `stage=archived` | `INFO promote.done` | 0 |

Promote lại bản đang mang alias không đổi gì. **`promote` không đổi API đang chạy**: phải `deploy` vào từng
project ([mục 5](#5-deploy-skill-vào-project-blue-green-canary)) thì người dùng của project đó mới nhận bản mới.

| Status | Khi nào | Tag `stage` |
|---|---|---|
| `draft` | vừa đăng ký, hoặc trượt gate | `candidate` / `rejected` |
| `active` | đang mang alias | `prod` |
| `deprecated` | bị bản mới thay | `archived` |

Xem kho trên giao diện web (**Skill Registry**) hoặc bằng lệnh `mlflow skills ...`:
[MLflow là gì, mục 8](mlflow.md#8-truy-vấn-bằng-python-và-cli).

## 4. Gateway của project

Client **không gọi thẳng API** mà gọi gateway của project, theo **tên skill**: `/<skill.name>/<đường dẫn của
API>`. Gateway cắt tiền tố rồi chuyển xuống API của skill đó. Danh sách skill của project và routing được đọc
trong Redis ở **mỗi request**, nên deploy thêm skill hay đổi bản không cần khởi động lại gateway. Mỗi project bật
gateway của mình một lần (chạy nền, service của hệ thống, hoặc một Terminal riêng):

```bash
skillops --project examples/projects/van-thu.yaml gateway      # gateway.host:gateway.port (0.0.0.0:8000)
skillops --project examples/projects/thu-nghiem.yaml gateway   # project khác: cổng 8001
curl localhost:8000/gateway/health
```

| Route của gateway | Dùng để |
|---|---|
| `GET /gateway/health` | Gateway còn sống; các skill của project và routing của từng skill |
| `GET /gateway/status` | Như `skillops --project ... status` |
| `/<skill>/...` | Chuyển nguyên (method, query, body, header, `X-Request-ID`) tới API của skill, đã cắt `/<skill>` |

Header `X-Upstream-Deployment`, `X-Upstream-Version` cho biết bản nào đã trả lời:

```bash
curl -i -X POST localhost:8000/phan-loai-van-ban/v1/classify -H 'Content-Type: application/json' \
  -d '{"text":"Báo cáo sự cố phần mềm eOffice không gửi được văn bản"}'
# X-Upstream-Deployment: v3-1a2b3c
# X-Upstream-Version: 3
# {"don_vi":"Phòng Kỹ thuật - CNTT","ly_do":"sự cố, phần mềm","skill_version":3}
```

| Tình huống | Gateway trả |
|---|---|
| Skill chưa được deploy vào project này | `404`, kèm danh sách skill của project |
| Skill có trong project nhưng chưa có bản nào phục vụ | `503` |
| Không kết nối được bản được chọn (canary vừa chết, bản cũ vừa tắt) | Thử lại một lần sang bản stable mới nhất; vẫn không được thì `502` |
| Redis gặp sự cố | Vẫn chuyển request theo danh sách skill và routing đọc được lần cuối |

Tên skill (`skill.name`) là tiền tố đường dẫn nên chỉ gồm chữ thường, số, `-`, `_` và khác `gateway`.

## 5. Deploy skill vào project (blue-green, canary)

```bash
P=examples/projects/van-thu.yaml
S=examples/phan-loai-van-ban/skillops.yaml
skillops --config $S --project $P deploy                      # version @prod, rollout.strategy của project
skillops --config $S --project $P deploy --strategy canary    # ghi đè chiến lược cho lần này
skillops --config $S --project $P deploy --version 7          # một version cụ thể thay vì @prod
skillops --config $S --project examples/projects/thu-nghiem.yaml deploy   # cùng skill, project khác
```

Deploy thành công thì skill được **đăng ký vào project** (gateway của project bắt đầu nhận `/<skill>/...`). Mỗi
version được đóng gói thành **một tiến trình API riêng**: `skillops --config <skillops.yaml> serve` ghim version
đó, cổng trong `api_port_range` của project, chỉ mở `127.0.0.1` cho gateway:

```mermaid
flowchart TB
    C["Client"] -->|"POST /phan-loai-van-ban/v1/classify"| G["Gateway của project :8000"]
    subgraph APIS["Tiến trình API của skill: mỗi version một tiến trình, chỉ mở cho máy nội bộ"]
        direction LR
        OLD["API v2 · bản đang chạy<br/>cổng 8101 · ghim version 2"]
        NEW["API v3 · bản mới<br/>cổng 8102 · ghim version 3"]
    end
    G -->|"stable: phần traffic còn lại"| OLD
    G -.->|"canary: x% traffic"| NEW
    G -->|"mỗi request: đọc skill + routing,<br/>đếm request đang chạy và lỗi"| R[("Redis<br/>skillops:van-thu:...")]
    OLD -.->|"heartbeat 5s"| R
    NEW -.->|"heartbeat 5s"| R
    D["skillops deploy"] -->|"① bật, health check, smoke test"| NEW
    D -->|"② đổi routing, đăng ký skill"| R
    D -->|"③ chờ request cũ xong, tắt"| OLD
```

Đọc sơ đồ:

- **Đường request**: Client → Gateway của project → API của skill. Gateway hỏi Redis skill có trong project
  không, bản nào đang nhận traffic, rồi chuyển tiếp. Với `bluegreen` không có nhánh canary.
- **Đường triển khai**: lệnh `deploy` chạy theo thứ tự ① → ② → ③. Bản mới hỏng ở ① thì dừng luôn, không có ② và ③.
- **Heartbeat** (nét đứt tới Redis): mỗi API tự báo còn sống vào Redis của project. `status` dùng nó để phát hiện
  API đã chết.

`deploy` làm lần lượt:

| Bước | Làm gì | Hỏng thì |
|---|---|---|
| 1. Khóa | Lấy khóa `lock:rollout` của skill trong project: mỗi lúc chỉ một lần triển khai | Từ chối, mã thoát 1 |
| 2. Đóng gói | Bật `python -m skillops --config <skillops.yaml> serve` ghim version đích, log ra `<log_dir>/<deploy_id>.log` | Tắt API mới, routing giữ nguyên, mã thoát 1 |
| 3. Health check | Chờ `GET /health` trả đúng **`deployment_id`, version và digest** như trong kho, tối đa `rollout.health_timeout_s` | Như trên |
| 4. Smoke test | Gọi thẳng `POST {invoke_path}` của API mới với `rollout.smoke_samples` câu đầu của goldset; phải `200` và đúng `skill_version` | Như trên |
| 5. Chuyển traffic | `bluegreen`: 100% một lần. `canary`: lần lượt theo `rollout.canary.steps`, mỗi bước chờ `step_interval_s`, theo dõi tỉ lệ lỗi | Canary lỗi vượt `max_error_rate` (khi đã có `min_requests` request) hoặc tiến trình chết: rút traffic về bản cũ, tắt API mới, mã thoát 1 |
| 6. Đăng ký | Ghi skill vào project (`skills` trong Redis) | |
| 7. Drain | Bản cũ ra khỏi routing; chờ các request gateway đang chuyển tới nó chạy xong (tối đa `rollout.drain_timeout_s`) | Hết giờ thì vẫn tắt, ghi `WARNING deploy.drain.timeout` |
| 8. Tắt API cũ | SIGTERM cả nhóm tiến trình (uvicorn tắt êm), quá 10 giây thì SIGKILL | |

Kết quả in JSON ra stdout:

```json
{"project": "van-thu", "skill": "phan-loai-van-ban", "ok": true, "version": 3,
 "deploy_id": "v3-1a2b3c", "message": "đã triển khai"}
```

Nguyên tắc: **bản mới chưa đạt thì bản cũ không bị đụng tới.** Routing chỉ đổi sau khi bản mới qua bước 3 và 4;
lần đầu deploy mà hỏng thì skill không vào project. Bản đang phục vụ đúng version đích thì `deploy` không làm gì.
Lần đầu triển khai hoặc khi bản cũ không còn trả lời thì `canary` được chuyển thẳng 100%. Mỗi project triển khai
độc lập: deploy vào `thu-nghiem` không đụng tới `van-thu`.

Tiến trình API do `deploy` dựng được ghim version và biết Redis của project (biến `SKILLOPS_PIN_VERSION`,
`SKILLOPS_DEPLOYMENT_ID`, `SKILLOPS_STATE_URL`, `SKILLOPS_STATE_PREFIX` do launcher đặt, không đặt tay): không đi
theo alias, `POST /admin/reload` trả `409`. Đổi bản luôn bằng `deploy`.

## 6. Rollback

```bash
skillops --config $S --project $P rollback           # rollout.strategy; --strategy để ghi đè
```

Dựng lại version phục vụ ngay trước bản hiện tại của skill **trong project đó** (`previous_version` trong Redis)
theo đúng các bước của `deploy`. Lệnh này **không đổi alias** `@prod`, nên `status` cảnh báo "`@prod` là vN nhưng
đang phục vụ vM". Muốn chốt việc quay lại trong kho thì chuyển alias (không qua gate):

```bash
set -a; source .env; set +a
mlflow skills set-alias skills:/phan-loai-van-ban --alias prod --version 7
```

Hoặc deploy thẳng một version cụ thể: `skillops --config $S --project $P deploy --version 7`.

## 7. Theo dõi: status

```bash
skillops --project $P status                  # cả project: mọi skill đã deploy vào project
skillops --config $S --project $P status      # chỉ một skill
curl localhost:8000/gateway/status            # như dòng đầu, hỏi qua gateway
```

Kết quả gồm `project`, `gateway`, `skills` (mỗi skill một mục bên dưới) và `warnings` (gộp cảnh báo của mọi
skill, dạng `<skill>: <cảnh báo>`).

| Mục của một skill | Nội dung |
|---|---|
| `route` | Tiền tố trên gateway (`/phan-loai-van-ban`) |
| `prod_version` | Version `@prod` đang trỏ tới trong kho (MLflow tắt thì `null`, các mục khác vẫn có) |
| `routing` | Bản `stable` và `canary` đang nhận traffic, tỉ lệ canary, `previous_version` |
| `rollout` | Lần triển khai gần nhất: chiến lược, từ/tới version, giai đoạn (`launch`, `health`, `smoke`, `canary`, `switch`, `drain`, `done`, `failed`), lỗi |
| `deployments` | Các API đang chạy: trạng thái, pid, tiến trình còn sống không, heartbeat cuối, số request đang chạy, số request / lỗi, kết quả gọi `/health` ngay lúc đó |
| `history` | Vài bản đã tắt hoặc hỏng gần nhất |
| `warnings` | Bất thường cần xử lý: chưa có bản nào phục vụ, bản stable không trả lời, mất heartbeat, bản đang phục vụ khác `@prod`, đang có lần triển khai chạy, không đọc được `skillops.yaml` đã đăng ký |

`status` cả project đọc lại `skillops.yaml` mà skill đã đăng ký lúc deploy (để biết `@prod`); file đó phải còn ở
đúng chỗ trên máy chạy lệnh.

Trạng thái của một API (`deploy:<id>` → `status`):

| Trạng thái | Nghĩa |
|---|---|
| `starting` | Vừa bật, chưa qua health check |
| `healthy` | Qua health check và smoke test, chưa nhận traffic |
| `canary` | Đang nhận một phần traffic |
| `live` | Bản stable, nhận toàn bộ traffic (trừ phần canary) |
| `draining` | Đã rút khỏi routing, chờ request đang chạy xong |
| `stopped` | Đã tắt |
| `failed` | Hỏng khi triển khai, đã tắt; bản cũ vẫn phục vụ |

Key trong Redis (`<project>` là tên project, `<skill>` là `skill.name`):

| Key | Kiểu | Ai ghi | Nội dung |
|---|---|---|---|
| `skillops:<project>:skills` | hash | `deploy`, `undeploy` | Skill của project: tên → config, uri, thời điểm đăng ký |
| `skillops:<project>:<skill>:routing` | hash | `deploy` | `stable`, `canary` (deploy_id, url, version), `canary_weight`, `previous_version` |
| `...:<skill>:deploy:<id>` | hash | `deploy` | Một tiến trình API: version, digest, cổng, pid, trạng thái, thời điểm bật/tắt, lỗi |
| `...:<skill>:deploys` | set | `deploy` | Các deploy_id đã biết |
| `...:<skill>:alive:<id>` | string, hết hạn sau 15 giây | chính API, 5 giây một lần | Heartbeat: còn key là API còn sống |
| `...:<skill>:inflight:<id>`, `req:<id>`, `err:<id>` | counter | gateway | Request đang chạy (cho drain), tổng request và số lỗi (cho canary) |
| `...:<skill>:rollout` | hash | `deploy` | Lần triển khai gần nhất |
| `...:<skill>:lock:rollout` | string, có hạn | `deploy` | Khóa: mỗi lúc một lần triển khai |
| `...:<skill>:events` | stream (giữ ~1000) | `deploy` | Lịch sử sự kiện triển khai |

```bash
docker exec skillops_redis redis-cli XREVRANGE skillops:van-thu:phan-loai-van-ban:events + - COUNT 10
```

Redis gặp sự cố thì gateway vẫn chuyển request theo thông tin đọc được lần cuối, API vẫn phục vụ (chỉ mất
heartbeat); riêng `deploy`, `rollback`, `status`, `undeploy` không chạy được cho tới khi Redis trở lại.

## 8. Gỡ skill khỏi project: undeploy

```bash
skillops --config $S --project $P undeploy    # một skill: tắt API, xóa routing, gỡ khỏi project
skillops --project $P undeploy                # mọi skill của project
```

Sau khi gỡ, gateway của project trả `404` cho `/<skill>/...`. Các project khác không bị ảnh hưởng.

## 9. Chế độ một tiến trình

Không gateway, không Redis, không project: dùng khi chạy thử nhanh hoặc khi đã có hạ tầng khác lo việc chuyển
traffic. API tự đi theo alias:

```bash
skillops --config $S serve --port 8000          # api.host / api.port trong skillops.yaml
# có bản @prod mới thì nạp lại tại chỗ, các request đang xử lý vẫn dùng bản cũ cho tới khi xong:
curl -X POST localhost:8000/admin/reload
# chạy bằng uvicorn: vẫn đi qua factory của skillops, config lấy từ SKILLOPS_CONFIG
SKILLOPS_CONFIG=$S uvicorn skillops.api:SkillAPIFactory.factory --factory --host 0.0.0.0 --port 8000
```

Có nhiều instance thì phải gọi reload trên từng instance và không có trạng thái chung nào cho biết instance nào
đang chạy bản nào: đó là lý do có project, gateway và Redis. `api.port` và cổng gateway của project ví dụ cùng là
8000, nên không chạy hai chế độ cùng lúc trên một máy.

## 10. Đưa vào CI/CD

Mọi lệnh có mã thoát rõ ràng và stdout chỉ in kết quả, nên ghép thẳng vào pipeline. Ví dụ job ship version `$V`
vào project prod:

```bash
set -e
export SKILLOPS_CONFIG=examples/phan-loai-van-ban/skillops.yaml
export SKILLOPS_PROJECT=examples/projects/van-thu.yaml
skillops promote --version "$V"                  # mã 1: không đạt gate / kém bản đang chạy → dừng
skillops deploy --strategy canary                # mã 1: bản mới không đạt → bản cũ vẫn phục vụ, dừng
skillops status | python -c 'import json,sys; w=json.load(sys.stdin)["warnings"]; sys.exit(1 if w else 0)'
```

Deploy cùng version vào nhiều project thì lặp lại `deploy` với từng `--project`. Job chạy trên máy (hoặc runner)
đứng cạnh gateway của project, vì `deploy` bật tiến trình API trên chính máy chạy lệnh. Kiểm chuẩn code của repo
do GitHub Actions lo ([Chuẩn code và CI](phat-trien-thu-vien.md#2-chuẩn-code-và-ci)).

## 11. Lưu ý khi ra môi trường thật

- `/admin/reload` của API và `/gateway/status` **không có xác thực**: đặt sau mạng nội bộ hoặc thêm lớp bảo vệ
  trước khi mở ra ngoài. Tiến trình API chỉ mở `127.0.0.1`; chỉ gateway nhận request từ ngoài.
- Tên project là ranh giới trong Redis: hai file project trùng tên sẽ dùng chung trạng thái. Đặt tên khác nhau
  cho mỗi môi trường / nhóm dịch vụ.
- `deploy` bật tiến trình API trên chính máy chạy lệnh. Chạy nhiều máy hay trên Kubernetes thì bước "đóng gói"
  sẽ là container (thay `ProcessLauncher`), còn gateway, Redis và các bước kiểm tra giữ nguyên.
- Script trong skill là code chạy trên máy chủ API ([Một skill gồm những gì](phat-trien-skill.md#1-một-skill-gồm-những-gì)):
  giới hạn ai được `register` và `promote`.
- Các lời gọi API của người dùng hiện không được ghi lên MLflow.
