# Luồng ship lên prod

[← README](../README.md)

Dành cho **người deploy / vận hành**, hoặc CI. Bạn lo hai thứ: **config project** (gateway, Redis, cổng, cách
rollout) và **đóng gói skill thành API cho từng project**; rồi deploy, theo dõi, rollback. Mỗi project có **một
gateway riêng**; client gọi gateway của project theo tên skill.

Bạn **không cần** gì của người phát triển skill (`skillops.yaml`, goldset, scorer, thư mục `skills/`): skill lấy
từ MLflow Skill Registry theo **tên + version**, agent đã eval nằm trong tag của version.

| | |
|---|---|
| Cần cài | `pip install -e ".[api,deploy]"` ([Cài đặt](../README.md#cài-đặt)) |
| Cần chạy | MLflow server và Redis ([Chuẩn bị hạ tầng](#1-chuẩn-bị-hạ-tầng)) |
| Config | **File của project** (mỗi project một file, [mục 2](#2-project-file-config-và-gateway-riêng)) + lớp API của bạn (nếu có, [mục 3](#3-đóng-gói-skill-thành-api-cho-từng-project)) |
| Thư mục làm việc | Ví dụ: `examples/phan-loai-van-ban/trien-khai/` (`van-thu.yaml`, `thu-nghiem.yaml`, `classify_api.py`) |
| Đầu vào | **Tên skill + version** mang `@prod` (đã eval, promote) ([Bàn giao](phat-trien-skill.md#8-bàn-giao-cho-người-deploy)) |
| Ảnh hưởng người dùng | Có, từ lúc gateway của project chuyển traffic sang bản mới |

Alias, status, version là khái niệm của MLflow Skill Registry: xem [MLflow là gì](mlflow.md#4-skill-registry-kho-skill-có-phiên-bản).

```mermaid
flowchart LR
    PR["người phát triển bàn giao<br/>tên skill, @prod = n"] --> D["skillops --project P deploy --skill tên<br/>API theo skills.tên.api của P<br/>bluegreen | canary"]
    F["file project P<br/>+ lớp API"] --> D
    D -->|"API mới đạt"| L["gateway của project P<br/>/&lt;skill&gt;/... → API n"]
    D -.->|"không đạt"| K["bản cũ vẫn phục vụ<br/>mã thoát 1"]
    L --> S["skillops status"]
    L -.->|"có vấn đề"| RB["skillops rollback"]
```

**Mục lục:** [1. Chuẩn bị hạ tầng](#1-chuẩn-bị-hạ-tầng) · [2. Project: file config và gateway riêng](#2-project-file-config-và-gateway-riêng) · [3. Đóng gói skill thành API cho từng project](#3-đóng-gói-skill-thành-api-cho-từng-project) · [4. Gateway của project](#4-gateway-của-project) · [5. Deploy skill vào project](#5-deploy-skill-vào-project-blue-green-canary) · [6. Rollback](#6-rollback) · [7. Theo dõi: status](#7-theo-dõi-status) · [8. Gỡ skill khỏi project: undeploy](#8-gỡ-skill-khỏi-project-undeploy) · [9. Chế độ một tiến trình](#9-chế-độ-một-tiến-trình) · [10. Đưa vào CI/CD](#10-đưa-vào-cicd) · [11. Lưu ý khi ra môi trường thật](#11-lưu-ý-khi-ra-môi-trường-thật)

---

## 1. Chuẩn bị hạ tầng

| Thành phần | Dùng để | Trong ví dụ (`docker-compose.yml`) |
|---|---|---|
| MLflow tracking server (`--serve-artifacts`) | Skill Registry, run eval | `mlflow`, http://localhost:5001 |
| Postgres + kho file S3 | Lưu dữ liệu của MLflow | `postgres`, `minio` (http://localhost:9001) |
| Redis | Trạng thái của các project: skill nào trong project, routing, tiến trình API, heartbeat, khóa | `redis`, `localhost:6379` |
| Máy chạy gateway + API | `skillops gateway`, `skillops deploy` bật tiến trình API trên chính máy này | máy của bạn |

```bash
docker compose up -d
cp .env.example .env          # MLFLOW_TRACKING_URI, MinIO, REDIS_URL, API key của model...
```

Máy chạy gateway và API chỉ cần: skillops (`[api,deploy]`), **file của project** và lớp API đi kèm (ví dụ
`classify_api.py` cạnh file project), `.env` trỏ tới MLflow và Redis (cùng API key của model mà skill đã eval
dùng). **Không cần** `skillops.yaml`, goldset, scorer hay thư mục `skills/` của người phát triển: API tải đúng
version từ kho (MLflow kiểm digest), agent lấy từ tag của version. Đổi bản skill, kể cả đổi script, không cần
build lại.

## 2. Project: file config và gateway riêng

**Project** là một nhóm skill phục vụ chung sau **một gateway**: mỗi project một file YAML, một cổng gateway. Ví
dụ trong [examples/phan-loai-van-ban/trien-khai](../examples/phan-loai-van-ban/trien-khai): `van-thu` (prod, cổng
8000) và `thu-nghiem` (môi trường thử, cổng 8001). Skill nào vào project nào là do lệnh `deploy --skill`
chỉ định, nên cùng một skill deploy được vào nhiều project; mục `skills` của file project chỉ mô tả **cách đóng
gói** từng skill ([mục 3](#3-đóng-gói-skill-thành-api-cho-từng-project)).

```yaml
# examples/phan-loai-van-ban/trien-khai/van-thu.yaml
project: van-thu                       # tên project (bắt buộc): chữ thường, số, - hoặc _
mlflow: {tracking_uri: "${MLFLOW_TRACKING_URI:-http://localhost:5001}"}   # Skill Registry để tải skill
redis_url: ${REDIS_URL:-redis://localhost:6379/0}
gateway: {host: 0.0.0.0, port: 8000}   # mỗi project một cổng gateway
api_port_range: 8101-8199              # cổng cho các tiến trình API của project (chỉ mở 127.0.0.1)
rollout:
  strategy: ${ROLLOUT_STRATEGY:-bluegreen}   # bluegreen | canary (--strategy ghi đè)
  canary: {steps: [10, 50, 100], step_interval_s: 30, max_error_rate: 0.05, min_requests: 5}
  health_timeout_s: 120
  smoke_samples: 3
  drain_timeout_s: 30
  request_timeout_s: 120               # timeout mỗi request smoke test (agent Claude CLI chậm)
skills:                                # cách đóng gói từng skill (mục 3)
  phan-loai-van-ban:
    api: {class: "classify_api:ClassifyAPI", input_field: text}
log: {level: "${LOG_LEVEL:-INFO}", format: "${LOG_FORMAT:-text}", dir: logs}   # dir: log từng tiến trình API
```

| Khóa | Mặc định | Nghĩa |
|---|---|---|
| `project` | (bắt buộc) | Tên project: tiền tố của mọi key trong Redis |
| `mlflow.tracking_uri`, `mlflow.env` | `http://localhost:5001` | MLflow có Skill Registry mà người phát triển đã promote vào |
| `redis_url` | `redis://localhost:6379/0` | Redis giữ trạng thái của project |
| `gateway.host`, `gateway.port` | `0.0.0.0`, `8000` | Địa chỉ gateway của project |
| `api_port_range` | `8101-8199` | Cổng cho các tiến trình API của project |
| `skills.<tên>` | (API gốc, alias prod) | Cách đóng gói skill: `alias`, `api`, `model`, `smoke_texts` ([mục 3](#3-đóng-gói-skill-thành-api-cho-từng-project)) |
| `log.level`, `log.format`, `log.dir` | `INFO`, `text`, `logs` | Log; `dir`: log của từng tiến trình API, tính theo thư mục chứa file project |
| `rollout.strategy` | `bluegreen` | `bluegreen` hoặc `canary` |
| `rollout.canary.steps` | `[10, 50, 100]` | % traffic qua bản mới, tăng dần, bước cuối luôn là 100 |
| `rollout.canary.step_interval_s` | `30` | Mỗi bước chờ bao lâu (giây) |
| `rollout.canary.max_error_rate`, `min_requests` | `0.05`, `5` | Ngưỡng lỗi (5xx, không kết nối được) và số request tối thiểu để xét |
| `rollout.health_timeout_s` | `120` | Chờ API mới sẵn sàng |
| `rollout.smoke_samples` | `3` | Số câu smoke test tối đa (`skills.<tên>.smoke_texts`, không có thì goldset trong run eval) |
| `rollout.drain_timeout_s` | `30` | Chờ request đang chạy trên bản cũ |
| `rollout.request_timeout_s` | `30` | Timeout mỗi request smoke test gửi tới API mới; agent Claude CLI (mỗi request vài lượt `claude -p`) nên đặt `120` |

`${VAR}` / `${VAR:-mặc định}` được nội suy từ biến môi trường; trước đó skillops nạp `.env` (cạnh file project,
không có thì tìm từ thư mục hiện tại đi lên). Config được kiểm ngay lúc nạp: thiếu / sai tên project, mục hoặc
khóa lạ, `strategy` lạ, `api_port_range` / `canary.steps` sai dạng, tên skill trong `skills` không dùng được làm
đường dẫn đều báo lỗi (mã thoát 2).

**Nhiều project dùng chung một Redis được**: mọi key có tiền tố `skillops:<project>:`, nên chỉ cần **tên project
khác nhau**. Nếu các gateway chạy cùng một máy thì thêm **`gateway.port` khác nhau** và **`api_port_range` không
chồng nhau** (launcher có thử cổng trước khi dùng, nhưng tách dải giúp dễ quản lý và tránh hai lệnh deploy tranh
cùng cổng).

| Project | Redis | Gateway | Cổng API |
|---|---|---|---|
| `van-thu` | `redis://localhost:6379/0` | `:8000` | `8101-8199` |
| `thu-nghiem` | `redis://localhost:6379/0` (chung) | `:8001` | `8201-8299` |

Lệnh của người deploy chọn project bằng `--project <file>` (hoặc biến `SKILLOPS_PROJECT`), đặt **trước** tên
lệnh; chọn skill bằng `--skill <tên skill>` sau tên lệnh. Không lệnh nào của người deploy đọc `--config`.

## 3. Đóng gói skill thành API cho từng project

Người deploy quyết định **API trả lời client thế nào** ở từng project: route, body, response. Cùng một skill có
thể đóng gói khác nhau ở hai project (ví dụ: `van-thu` dùng `ClassifyAPI` với `POST /v1/classify`, `thu-nghiem`
dùng API gốc `POST /v1/invoke`). Khai báo ở mục `skills.<tên skill>` của file project:

```yaml
skills:
  phan-loai-van-ban:
    alias: prod                          # version deploy khi không chỉ --version (mặc định prod)
    api:
      class: "classify_api:ClassifyAPI"  # module tìm theo thư mục chứa file project; bỏ trống: API gốc
      input_field: text                  # trường của request mang văn bản đưa cho agent (mặc định text)
    model: anthropic:claude-sonnet-4-5   # tùy chọn: thay model đã eval (key / provider của prod)
    smoke_texts: ["Báo cáo sự cố phần mềm eOffice"]   # tùy chọn: câu smoke test khi deploy
```

| Khóa | Mặc định | Nghĩa |
|---|---|---|
| `alias` | `prod` | Alias trong Skill Registry; `deploy` không có `--version` thì lấy version mang alias này |
| `api.class` | (API gốc `skillops.api:SkillAPI`) | Lớp kế thừa `SkillAPI`, dạng `module:Lop` |
| `api.input_field` | `text` | Tên trường văn bản trong body của API gốc / `smoke_request` mặc định |
| `model` | (giữ model đã eval) | Thay model của agent đã eval; mọi thứ khác của agent giữ nguyên, log `serve.agent.model_override` |
| `smoke_texts` | (goldset trong run eval) | Câu gọi thử bản mới; bỏ trống thì lấy `rollout.smoke_samples` câu đầu của goldset đã lưu trong run eval của version |

Skill không khai báo trong `skills` vẫn deploy được: API gốc, alias `prod`, agent đã eval, smoke test từ run eval.

**Agent khi phục vụ** lấy từ tag `agent` của version (ghi lúc người phát triển chạy `eval --version`): model,
system prompt, timeout script, kiểu output. Nhờ đó prod chạy đúng điều kiện đã qua gate mà người deploy không cần
`skillops.yaml`. Version chưa có tag này (chưa eval chính thức) thì `deploy` từ chối ngay, không dựng API nào.

### Viết lớp API

Phần base nằm trong skillops (`skillops.api.SkillAPI`, cần extra `[api]`). Người deploy chỉ **kế thừa và dùng
hook**; phần base luôn có và không ghi đè được (ghi đè `build`, `_lifespan`, `_health`, `_heartbeat`... báo
`TypeError` ngay khi định nghĩa lớp):

- **lifespan**: khi khởi động nạp đúng version được ghim (tiến trình do `deploy` dựng) hoặc bản đang mang alias,
  kiểm digest khi tải; tiến trình do `deploy` dựng còn gửi heartbeat vào Redis của project;
- **middleware**: mỗi request một `request_id` (lấy header `X-Request-ID` nếu có, trả lại trong response), gắn
  vào mọi dòng log, log `http.request`;
- **route**: `GET /health` (version, digest, model, `deployment_id` đang phục vụ), `POST /admin/reload` (nạp lại
  bản mang alias; tiến trình ghim version trả `409`), `POST {invoke_path}` (gọi skill, mặc định `/v1/invoke`).

| Hook | Mặc định | Dùng để |
|---|---|---|
| `title` | `"SkillOps API"` | Tên app |
| `invoke_path` | `"/v1/invoke"` | Đường dẫn route gọi skill (không được trùng route base) |
| `request_model` | `None`: model một trường chuỗi tên `api.input_field` | Body của request (phải có trường đó nếu tự khai báo) |
| `response_model` | `InvokeResponse` (`output`, `raw`, `valid_json`, `skill_version`) | Body trả về; `None` để không kiểm |
| `to_input(req)` | lấy trường `api.input_field` | Body → văn bản đưa cho agent |
| `to_response(result)` | trả nguyên kết quả `SkillService.invoke` | Kết quả → body trả về |
| `extra_routes(router)` | không thêm | Thêm route riêng (trùng route base → `ValueError`) |
| `on_startup()`, `on_shutdown()` | không làm gì | Việc riêng khi bật / tắt |
| `smoke_request(cfg, text)` (classmethod) | `{api.input_field: text}` | Body `deploy` gửi khi smoke test bản mới; đổi khi `request_model` khác mặc định |

Response nên giữ trường `skill_version`: smoke test của `deploy` dùng nó để chắc API mới phục vụ đúng version.
`result["output"]` là JSON skill trả về; định dạng của nó do người phát triển skill quy định (ở ví dụ:
`assets/output-schema.json` của skill).

Lớp API của project `van-thu` (`examples/phan-loai-van-ban/trien-khai/classify_api.py`, cạnh `van-thu.yaml`):

```python
from pydantic import BaseModel
from skillops.api import SkillAPI

class ClassifyResponse(BaseModel):
    don_vi: str | None
    ly_do: str
    skill_version: int

class ClassifyAPI(SkillAPI):
    title = "Skill API: phân loại văn bản"
    invoke_path = "/v1/classify"
    response_model = ClassifyResponse

    def to_response(self, result):
        out = result["output"] or {}
        return ClassifyResponse(don_vi=out.get("don_vi"), ly_do=str(out.get("ly_do", result["raw"])),
                                skill_version=result["skill_version"])
```

Lớp trong `api.class` phải kế thừa `SkillAPI` (không thì lệnh thoát mã 2). Thử API của project trên máy với bản
đang mang alias, không cần gateway hay Redis ([Chế độ một tiến trình](#9-chế-độ-một-tiến-trình)):

```bash
cd examples/phan-loai-van-ban/trien-khai
skillops --project van-thu.yaml serve --skill phan-loai-van-ban --port 8000
curl -X POST localhost:8000/v1/classify -H 'Content-Type: application/json' \
  -d '{"text":"Báo cáo sự cố phần mềm eOffice không gửi được văn bản"}'
```

Văn bản người dùng gửi lên chỉ được ghi độ dài ở mức INFO (`text_len`), nội dung rút gọn chỉ có ở DEBUG.

## 4. Gateway của project

Client **không gọi thẳng API** mà gọi gateway của project, theo **tên skill**: `/<skill.name>/<đường dẫn của
API>`. Gateway cắt tiền tố rồi chuyển xuống API của skill đó. Danh sách skill của project và routing được đọc
trong Redis ở **mỗi request**, nên deploy thêm skill hay đổi bản không cần khởi động lại gateway. Mỗi project bật
gateway của mình một lần (chạy nền, service của hệ thống, hoặc một Terminal riêng):

```bash
cd examples/phan-loai-van-ban/trien-khai
skillops --project van-thu.yaml gateway      # gateway.host:gateway.port (0.0.0.0:8000)
skillops --project thu-nghiem.yaml gateway   # project khác: cổng 8001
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
cd examples/phan-loai-van-ban/trien-khai
P=van-thu.yaml; K=phan-loai-van-ban
skillops --project $P deploy --skill $K                       # version @prod, rollout.strategy của project
skillops --project $P deploy --skill $K --strategy canary     # ghi đè chiến lược cho lần này
skillops --project $P deploy --skill $K --version 7           # một version cụ thể thay vì @prod
skillops --project thu-nghiem.yaml deploy --skill $K          # cùng skill, project khác, đóng gói khác
```

Deploy thành công thì skill được **đăng ký vào project** (gateway của project bắt đầu nhận `/<skill>/...`). Mỗi
version được đóng gói thành **một tiến trình API riêng**: `skillops --project <file> serve --skill <tên>` với lớp
API của project, ghim version đó, cổng trong `api_port_range`, chỉ mở `127.0.0.1` cho gateway:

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
| 0. Kiểm version | Version đích phải có tag `agent` (đã eval chính thức) | Từ chối ngay, không dựng gì, mã thoát 1 |
| 1. Khóa | Lấy khóa `lock:rollout` của skill trong project: mỗi lúc chỉ một lần triển khai | Từ chối, mã thoát 1 |
| 2. Đóng gói | Bật `python -m skillops --project <file> serve --skill <tên>` ghim version đích, log ra `<log.dir>/<deploy_id>.log` | Tắt API mới, routing giữ nguyên, mã thoát 1 |
| 3. Health check | Chờ `GET /health` trả đúng **`deployment_id`, version và digest** như trong kho, tối đa `rollout.health_timeout_s` | Như trên |
| 4. Smoke test | Gọi thẳng `POST {invoke_path}` của API mới với tối đa `rollout.smoke_samples` câu (`skills.<tên>.smoke_texts`, không có thì goldset trong run eval của version, không có nữa thì `"ping"`); phải `200` và đúng `skill_version` | Như trên |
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
skillops --project $P rollback --skill $K            # rollout.strategy; --strategy để ghi đè
```

Dựng lại version phục vụ ngay trước bản hiện tại của skill **trong project đó** (`previous_version` trong Redis)
theo đúng các bước của `deploy`. Lệnh này **không đổi alias** `@prod`, nên `status` cảnh báo "`@prod` là vN nhưng
đang phục vụ vM". Muốn chốt việc quay lại trong kho thì chuyển alias (không qua gate):

```bash
set -a; source .env; set +a
mlflow skills set-alias skills:/phan-loai-van-ban --alias prod --version 7
```

Hoặc deploy thẳng một version cụ thể: `skillops --project $P deploy --skill $K --version 7`.

## 7. Theo dõi: status

```bash
skillops --project $P status                  # cả project: mọi skill đã deploy vào project
skillops --project $P status --skill $K       # chỉ một skill
curl localhost:8000/gateway/status            # như dòng đầu, hỏi qua gateway
```

Kết quả gồm `project`, `gateway`, `skills` (mỗi skill một mục bên dưới) và `warnings` (gộp cảnh báo của mọi
skill, dạng `<skill>: <cảnh báo>`).

| Mục của một skill | Nội dung |
|---|---|
| `route` | Tiền tố trên gateway (`/phan-loai-van-ban`) |
| `skill`, `api` | URI theo alias trong kho; lớp API mà project dùng cho skill |
| `prod_version` | Version `@prod` đang trỏ tới trong kho (MLflow tắt thì `null`, các mục khác vẫn có) |
| `routing` | Bản `stable` và `canary` đang nhận traffic, tỉ lệ canary, `previous_version` |
| `rollout` | Lần triển khai gần nhất: chiến lược, từ/tới version, giai đoạn (`launch`, `health`, `smoke`, `canary`, `switch`, `drain`, `done`, `failed`), lỗi |
| `deployments` | Các API đang chạy: trạng thái, pid, tiến trình còn sống không, heartbeat cuối, số request đang chạy, số request / lỗi, kết quả gọi `/health` ngay lúc đó |
| `history` | Vài bản đã tắt hoặc hỏng gần nhất |
| `warnings` | Bất thường cần xử lý: chưa có bản nào phục vụ, bản stable không trả lời, mất heartbeat, bản đang phục vụ khác `@prod`, đang có lần triển khai chạy |

`status` chỉ cần file project: `@prod` hỏi thẳng MLflow theo `mlflow` và `skills.<tên>.alias` của project.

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
| `skillops:<project>:skills` | hash | `deploy`, `undeploy` | Skill của project: tên → uri, lớp API, thời điểm đăng ký |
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
skillops --project $P undeploy --skill $K     # một skill: tắt API, xóa routing, gỡ khỏi project
skillops --project $P undeploy                # mọi skill của project
```

Sau khi gỡ, gateway của project trả `404` cho `/<skill>/...`. Các project khác không bị ảnh hưởng.

## 9. Chế độ một tiến trình

Không gateway, không Redis: dùng khi chạy thử nhanh hoặc khi đã có hạ tầng khác lo việc chuyển traffic. Vẫn
dùng file project (lớp API, MLflow, model) nhưng API tự đi theo alias, agent theo tag của version:

```bash
skillops --project $P serve --skill $K --port 8000     # mặc định host 0.0.0.0, cổng 8000
# có bản @prod mới thì nạp lại tại chỗ, các request đang xử lý vẫn dùng bản cũ cho tới khi xong:
curl -X POST localhost:8000/admin/reload
# chạy bằng uvicorn: vẫn đi qua factory của skillops
SKILLOPS_PROJECT=$P SKILLOPS_SKILL=$K uvicorn skillops.api:SkillAPIFactory.factory --factory --port 8000
```

Có nhiều instance thì phải gọi reload trên từng instance và không có trạng thái chung nào cho biết instance nào
đang chạy bản nào: đó là lý do có project, gateway và Redis. Cổng mặc định và cổng gateway của project ví dụ cùng
là 8000, nên không chạy hai chế độ cùng lúc trên một máy với cùng cổng.

## 10. Đưa vào CI/CD

Mọi lệnh có mã thoát rõ ràng và stdout chỉ in kết quả, nên ghép thẳng vào pipeline. Hai vai thường là hai job
(hai repo) riêng. Job của người phát triển đưa version lên `@prod` (`skillops all --skill ...` hoặc
`register` / `eval --version` / `promote`, [Luồng phát triển](phat-trien-skill.md#2-vòng-lặp-phát-triển)). Job
deploy của người deploy chỉ cần repo chứa file project:

```bash
set -e
export SKILLOPS_PROJECT=van-thu.yaml
skillops deploy --skill phan-loai-van-ban --strategy canary   # mã 1: bản mới không đạt → bản cũ vẫn phục vụ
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
