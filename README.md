# skillops: phát triển và ship skill của AI agent lên prod bằng MLflow

`skillops` là thư viện Python cho vòng đời của một skill của AI agent (deepagents): **chấm điểm, đăng ký, xét
duyệt** trên MLflow Skill Registry, rồi **đóng gói thành API và chuyển traffic** sang bản mới không gián đoạn
(blue-green, canary) qua một gateway.

Có hai luồng làm việc, thường do hai vai khác nhau phụ trách. README chia theo hai luồng đó:

| | [Phần A. Luồng phát triển skill](#phần-a-luồng-phát-triển-skill) | [Phần B. Luồng ship lên prod](#phần-b-luồng-ship-lên-prod) |
|---|---|---|
| Ai làm | Người viết skill (BA, dev) | Người deploy / vận hành, hoặc CI |
| Làm gì | Sửa skill, goldset, cách chấm, API; chấm tới khi đạt | Xét duyệt version, gắn `@prod`, deploy thành API, theo dõi, rollback |
| Cài | `pip install -e ".[api]"` | `pip install -e ".[api,deploy]"` + MLflow, Redis |
| Lệnh | `eval --skill`, `register`, `eval --version`, `serve` (thử) | `promote`, `gateway`, `deploy`, `status`, `rollback`, `undeploy` |
| Kết quả | Một **version** trong kho, đã có điểm | API phục vụ người dùng bằng đúng version đó |
| Ảnh hưởng người dùng | Không: version mới chỉ là `draft` | Có, từ lúc gateway chuyển traffic sang bản mới |

Hai luồng gặp nhau ở **một con số: version `n` trong Skill Registry** (đã chấm, điểm nằm trên tag của version).
Người phát triển bàn giao `n`; người deploy không cần thư mục skill, chỉ cần `n`.

```mermaid
flowchart LR
    subgraph A["Phần A. Phát triển skill (draft, người dùng không bị ảnh hưởng)"]
        A1["Sửa skill, goldset,<br/>scorer, API"] --> A2["eval --skill<br/>chấm thư mục trên máy"]
        A2 -->|"chưa đạt"| A1
        A2 -->|"đạt"| A3["register<br/>→ version n (draft)"]
        A3 --> A4["eval --version n<br/>điểm chính thức"]
    end
    subgraph B["Phần B. Ship lên prod"]
        B1{"promote n<br/>đạt gate?"} -->|"đạt"| B2["@prod = n"]
        B2 --> B3["deploy<br/>dựng API ghim n, kiểm tra"]
        B3 -->|"đạt"| B4["gateway chuyển traffic<br/>blue-green / canary"]
        B3 -.->|"không đạt"| B5["bản cũ vẫn phục vụ"]
        B4 -.->|"có vấn đề"| B6["rollback"]
        B4 --> B7["status"]
    end
    A4 -->|"bàn giao version n"| B1
    B1 -.->|"trượt: sửa tiếp"| A1
```

Thư mục [examples/phan-loai-van-ban](examples/phan-loai-van-ban) là ví dụ đầy đủ cho cả hai luồng: agent văn thư
phân loại văn bản đến về đúng phòng ban.

**Mục lục**

- Chung: [1. Khái niệm](#1-khái-niệm) · [2. Cài đặt](#2-cài-đặt) · [3. Chạy thử ví dụ](#3-chạy-thử-ví-dụ) ·
  [4. File config](#4-file-config) · [5. CLI](#5-cli)
- Phần A. Phát triển skill: [A1. Một skill gồm những gì](#a1-một-skill-gồm-những-gì) ·
  [A2. Vòng lặp phát triển](#a2-vòng-lặp-phát-triển) · [A3. Chấm điểm](#a3-chấm-điểm) ·
  [A4. Những gì được ghi lên MLflow](#a4-những-gì-được-ghi-lên-mlflow) · [A5. Viết API cho skill](#a5-viết-api-cho-skill) ·
  [A6. Python API](#a6-python-api) · [A7. Dùng model thật](#a7-dùng-model-thật) ·
  [A8. Bàn giao cho người deploy](#a8-bàn-giao-cho-người-deploy)
- Phần B. Ship lên prod: [B1. Chuẩn bị hạ tầng](#b1-chuẩn-bị-hạ-tầng) · [B2. Xét duyệt: promote](#b2-xét-duyệt-promote) ·
  [B3. Gateway](#b3-gateway) · [B4. Deploy không gián đoạn](#b4-deploy-không-gián-đoạn-blue-green-canary) ·
  [B5. Rollback](#b5-rollback) · [B6. Theo dõi: status](#b6-theo-dõi-status) ·
  [B7. Chế độ một tiến trình](#b7-chế-độ-một-tiến-trình) · [B8. Đưa vào CI/CD](#b8-đưa-vào-cicd) ·
  [B9. Lưu ý khi ra môi trường thật](#b9-lưu-ý-khi-ra-môi-trường-thật)
- Phần C. Phát triển thư viện: [C1. Kiến trúc code](#c1-kiến-trúc-code) · [C2. Chuẩn code và CI](#c2-chuẩn-code-và-ci) ·
  [C3. Chuẩn log](#c3-chuẩn-log)
- [Gặp lỗi](#gặp-lỗi)

---

## 1. Khái niệm

**MLflow** là phần mềm mã nguồn mở để theo dõi và quản lý mô hình AI, chạy thành một server có giao diện web.
skillops dùng hai phần: **Tracking** (lưu kết quả mỗi lần chấm điểm, một *run*) và **Skill Registry** (lưu từng
bản skill thành *version*, đánh dấu bản phục vụ bằng *alias*).

| Thuật ngữ | Nghĩa | Trong ví dụ |
|---|---|---|
| **Experiment** | "Cuốn sổ" gom các run cùng chủ đề | `skill-phan-loai-van-ban` |
| **Run** | Một lần chấm điểm: param, metric, artifact | mỗi lần `skillops eval` |
| **Skill version** | Một bản skill trong kho, đánh số tự động | `skills:/phan-loai-van-ban/2` |
| **Alias** | Tên gắn vào một version, chuyển được sang version khác | `@prod` = bản được phép phục vụ |
| **Tag / Status** | Nhãn `khóa = giá trị` / trạng thái của version | `accuracy = 1.0`; `draft`, `active`, `deprecated` |
| **Digest** | "Dấu vân tay" của cả thư mục skill | hai version cùng digest thì nội dung giống hệt |
| **Goldset** | Tập câu mẫu có đáp án đúng, dùng để chấm | `examples/phan-loai-van-ban/data/eval.jsonl` |
| **Gate** | Ngưỡng điểm tối thiểu để được lên alias | `accuracy >= 0.85` |
| **Deployment** | Một tiến trình API ghim đúng một version, có `deploy_id` | `v3-1a2b3c` trên cổng 8102 |
| **Gateway** | Điểm vào cố định cho client, chuyển request tới deployment đang phục vụ | `skillops gateway`, cổng 8000 |
| **Stable / Canary** | Bản nhận phần lớn traffic / bản mới nhận thử `x%` traffic | stable v2, canary v3 10% |
| **Blue-green / Canary** | Chuyển 100% traffic một lần / chuyển dần theo từng bước, theo dõi lỗi | `deploy.strategy` |

Bản được chấm, bản được duyệt và bản được phục vụ là **cùng một version trong kho**: MLflow kiểm digest mỗi lần
tải skill, `deploy` kiểm lại version + digest của API mới trước khi cho nhận traffic.

> Skill Registry có từ MLflow 3.18 và còn ở giai đoạn thử nghiệm; skillops ghim `mlflow==3.18.1`. Đăng ký skill
> cần tracking server HTTP bật `--serve-artifacts` (không dùng thẳng `sqlite:///` được).

## 2. Cài đặt

Cần **Python 3.11**. Thư viện đóng gói bằng `setup.py`, chọn extra theo vai:

```bash
pip install -e .                      # lõi: config, agent, eval, registry, CLI `skillops`
pip install -e ".[api]"               # + SkillAPI (fastapi, uvicorn)            → người phát triển skill
pip install -e ".[api,deploy]"        # + gateway, deploy (redis, httpx)         → người deploy
pip install -e ".[api,deploy,dev]"    # + công cụ dev (black, flake8, pytest...) → người sửa thư viện
```

| Extra | File | Gồm |
|---|---|---|
| (lõi) | `requirements.txt` | deepagents, mlflow, boto3, python-dotenv, pandas, pyyaml |
| `api` | `requirements-api.txt` | fastapi, uvicorn |
| `deploy` | `requirements-deploy.txt` | redis, httpx |
| `dev` | `requirements-dev.txt` | black, isort, flake8, mypy, pylint, pytest, fakeredis... |

Trong repo này chỉ cần (cần **uv**: `curl -LsSf https://astral.sh/uv/install.sh | sh`):

```bash
make venv                     # xóa .venv cũ, tạo lại từ đầu (Python 3.11, qua uv), cài -e ".[api,deploy,dev]"
source .venv/bin/activate
```

`make venv` lần nào cũng tạo lại `.venv` từ đầu. `make style` / `make test` thì không: chúng chỉ cài khi
`.venv` chưa có, `setup.py` / `requirements*.txt` vừa đổi, hoặc `.venv` dùng Python khác 3.11 / được chép từ
thư mục khác. Build gói: `python setup.py sdist bdist_wheel` (wheel chỉ chứa `skillops/`).

## 3. Chạy thử ví dụ

```bash
docker compose up -d          # MLflow 3.18.1 (http://localhost:5001) + Postgres + MinIO + Redis
curl localhost:5001/health    # in OK là xong (lần đầu mất vài phút)
cp .env.example .env          # thông tin kết nối và secret; thường không cần sửa
bash examples/phan-loai-van-ban/run_demo.sh
```

`run_demo.sh` đi qua cả hai luồng:

| Bước | Luồng | Lệnh | Kết quả |
|---|---|---|---|
| 1 | A → B | `skillops all --skill skills/v1/...` | v1 **trượt gate** (accuracy 0.54, mã thoát 1) |
| 2 | A → B | `skillops all --skill skills/v2/...` | v2 **lên @prod** (0.92) |
| 3 | B | `skillops gateway &`, `skillops deploy` | API ghim v2 sau gateway :8000 |
| 4 | A → B | `skillops eval --skill skills/v3/...`, `skillops all ...` | v3 (1.0) thay v2 trên `@prod` |
| 5 | B | `skillops deploy` trong lúc có traffic | API v3 nhận traffic, API v2 tắt; client không gặp lỗi |
| 6 | B | `skillops status` | Trạng thái service (JSON) |

```bash
ROLLOUT_STRATEGY=canary CANARY_STEP_INTERVAL_S=5 bash examples/phan-loai-van-ban/run_demo.sh   # chạy canary
```

Chạy lại script sẽ được version 4, 5...; từ lần hai, v2 bị giữ lại (`promote.kept_current`) vì `@prod` đang là
bản tốt hơn. Đó là đúng thiết kế. Xem kết quả trên http://localhost:5001: **Experiments** →
`skill-phan-loai-van-ban` (tick nhiều run rồi **Compare** để so), **Skill Registry** cho các version.

## 4. File config

Mỗi skill có một file YAML (`skillops.yaml`), dùng chung cho cả hai luồng. Đường dẫn tương đối tính theo **thư
mục chứa file YAML**. Giá trị `${VAR}` / `${VAR:-mặc định}` được nội suy từ biến môi trường; trước đó skillops
nạp `.env` (không ghi đè biến đã có): `.env` cạnh file YAML, không có thì tìm từ thư mục hiện tại đi lên.

| Mục | Ai dùng | Nội dung | Chi tiết |
|---|---|---|---|
| `mlflow` | cả hai | Tracking server, experiment, biến môi trường cho mlflow/boto | dưới đây |
| `skill` | cả hai | Tên skill trong kho, alias được phục vụ | dưới đây |
| `agent` | A | Model, system prompt, timeout script, kiểu output | [A2](#a2-vòng-lặp-phát-triển), [A7](#a7-dùng-model-thật) |
| `eval` | A (B đọc lại khi promote, smoke test) | Goldset, scorer, gate, compare_metric | [A3](#a3-chấm-điểm) |
| `api` | A viết lớp, B chạy | Lớp API kế thừa `SkillAPI`, host, port (chế độ một tiến trình) | [A5](#a5-viết-api-cho-skill) |
| `deploy` | B | Redis, chiến lược, cổng gateway / API, canary, thời gian chờ | [B4](#b4-deploy-không-gián-đoạn-blue-green-canary) |
| `log` | cả hai | Mức log, định dạng | [C3](#c3-chuẩn-log) |

```yaml
mlflow:
  tracking_uri: ${MLFLOW_TRACKING_URI:-http://localhost:5001}
  experiment: skill-phan-loai-van-ban
  env:                                   # tùy chọn: biến cho mlflow/boto, đặt vào môi trường khi chạy
    MLFLOW_S3_ENDPOINT_URL: ${MLFLOW_S3_ENDPOINT_URL:-http://localhost:9000}

skill:
  name: phan-loai-van-ban                # tên trong Skill Registry (bắt buộc)
  alias: prod                            # alias được promote / serve / deploy (mặc định prod)

agent:
  model: ${SKILL_MODEL:-offline}         # offline hoặc "<provider>:<model>" của LangChain
  system_prompt: "Bạn là trợ lý văn thư. ..."
  script_timeout_s: 30
  output: json                           # json: tách JSON trong câu trả lời; text: giữ nguyên

eval:
  dataset: data/eval.jsonl               # goldset (bắt buộc): .jsonl | .json | .csv | .parquet
  input_field: text                      # cột đưa cho agent (cũng là trường body mặc định của API)
  expected_field: label                  # cột đáp án (null: goldset không có đáp án)
  scorers:                               # bỏ trống: valid_json + exact_match
    - valid_json
    - {type: exact_match, output_key: don_vi, name: accuracy}
    - {type: json_schema, schema: assets/output-schema.json}
    - {type: custom, target: "phan_loai_scorers:CoLyDo"}
  gate:                                  # số = tối thiểu, hoặc {min: .., max: ..}
    accuracy: 0.85
    valid_json_rate: 1.0
  compare_metric: accuracy               # bản mới thấp hơn bản đang mang alias thì giữ bản cũ
  log_source: true                       # eval local: lưu thư mục skill đã chấm vào run (skill_src/)
  log_dataset: true                      # lưu goldset vào run (eval/dataset/ + mục Datasets)

api:
  class: "classify_api:ClassifyAPI"      # bỏ trống: SkillAPI gốc
  host: 0.0.0.0                          # host / port của `skillops serve` (chế độ một tiến trình)
  port: 8000

deploy:                                  # chỉ luồng ship (extra [deploy])
  redis_url: ${REDIS_URL:-redis://localhost:6379/0}
  strategy: ${ROLLOUT_STRATEGY:-bluegreen}   # bluegreen | canary
  gateway_port: 8000
  api_port_range: 8101-8199
  canary: {steps: [10, 50, 100], step_interval_s: 30, max_error_rate: 0.05, min_requests: 5}
  health_timeout_s: 120
  smoke_samples: 3
  drain_timeout_s: 30
  log_dir: logs

log:
  level: ${LOG_LEVEL:-INFO}
  format: ${LOG_FORMAT:-text}
```

Config được kiểm ngay lúc nạp, lỗi báo rõ ràng: thiếu `skill.name` / `eval.dataset`, mục hoặc khóa lạ, scorer
`type` lạ, tên scorer trùng, `gate` hoặc `compare_metric` tham chiếu metric không có scorer nào sinh ra,
`deploy.strategy` lạ, `api_port_range` / `canary.steps` sai dạng.

`.env` chỉ giữ thông tin kết nối và secret (`MLFLOW_TRACKING_URI`, `MLFLOW_S3_ENDPOINT_URL`,
`AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `SKILL_MODEL`, API key của model, `REDIS_URL`, `ROLLOUT_STRATEGY`,
`LOG_LEVEL`, `LOG_FORMAT`), xem `.env.example`. Mọi thứ khác nằm trong YAML.

## 5. CLI

```bash
skillops [--config skillops.yaml] <lệnh>     # hoặc: python -m skillops ...
```

`--config` đặt **trước** tên lệnh; bỏ trống thì lấy biến `SKILLOPS_CONFIG`, không có thì `./skillops.yaml`.

| Luồng | Lệnh | Làm gì | stdout |
|---|---|---|---|
| A | `eval --skill <thư mục>` | Chấm thư mục skill trên máy (chưa đăng ký), ghi run | `run_id` |
| A | `register --skill <thư mục>` | Đăng ký thành version mới (draft, `stage=candidate`) | số version |
| A | `eval --version <n>` | Tải version `<n>` về, chấm, ghi điểm lên tag của version | `run_id` |
| A | `serve [--host] [--port]` | Bật API một tiến trình, đi theo alias (thử API, hoặc [B7](#b7-chế-độ-một-tiến-trình)) | |
| B | `promote --version <n>` | Xét duyệt `<n>` lên alias ([B2](#b2-xét-duyệt-promote)) | |
| A + B | `all --skill <thư mục>` | `register` + `eval --version` + `promote` | |
| B | `gateway [--host] [--port]` | Bật gateway ([B3](#b3-gateway)) | |
| B | `deploy [--version <n>] [--strategy bluegreen\|canary]` | Dựng API mới, kiểm tra, chuyển traffic, tắt bản cũ ([B4](#b4-deploy-không-gián-đoạn-blue-green-canary)) | JSON |
| B | `rollback [--strategy ...]` | Dựng lại version phục vụ trước đó ([B5](#b5-rollback)) | JSON |
| B | `status` | Trạng thái service ([B6](#b6-theo-dõi-status)) | JSON |
| B | `undeploy` | Tắt mọi API đã deploy, xóa routing | JSON |

Log ra **stderr**, stdout chỉ in kết quả để script/CI lấy được:

```bash
V=$(skillops register --skill skills/v4/phan-loai-van-ban)
skillops eval --version "$V" > /dev/null
skillops promote --version "$V" || echo "version $V không lên prod"
```

Mã thoát: `0` thành công; `1` không lên alias, bản mới không đạt khi deploy, hoặc đang có lần triển khai khác;
`2` lỗi (config sai, lỗi kết nối...; chi tiết trong log, không in traceback thô). Đường dẫn `--skill` tương đối
tính theo thư mục hiện tại.

---

# Phần A. Luồng phát triển skill

Dành cho người viết skill. Mọi việc ở phần này **không ảnh hưởng người dùng**: version mới chỉ ở trạng thái
`draft`, chưa API nào phục vụ nó. Cần cài `pip install -e ".[api]"` và một MLflow server (mục 3); không cần Redis.

**Nguyên tắc: mọi lần chạy thử skill đều được ghi lên MLflow.** Muốn thử thì chấm bằng `eval`, không có lệnh
chạy thử nào mà không ghi lại.

## A1. Một skill gồm những gì

Skill theo chuẩn **Agent Skills** (deepagents hỗ trợ): thư mục có `SKILL.md` ở gốc và các thư mục phụ trợ.

```
examples/phan-loai-van-ban/skills/v3/phan-loai-van-ban/
├── SKILL.md                     # bắt buộc: frontmatter (name, description, metadata.version) + hướng dẫn
├── scripts/                     # bắt buộc: code agent chạy bằng tool execute
│   ├── phan_loai.py             #   --text "..." → in một dòng JSON
│   └── chuan_hoa.py
├── references/huong-dan-dinh-tuyen.md   # tài liệu agent đọc khi cần
└── assets/                      # dữ liệu dùng lúc chạy
    ├── bang-dinh-tuyen.json
    └── output-schema.json       # JSON Schema của kết quả (scorer json_schema dùng file này)
```

Frontmatter: `name` (tên skill, chữ thường và gạch nối), `description` (skill làm gì, khi nào dùng),
`metadata.version` (ghi vào param/tag `skill_version`). Tên trong `SKILL.md` khác `skill.name` của config thì
skillops cảnh báo `skill.name.mismatch` và dùng `skill.name`.

**Agent dùng skill**: agent ban đầu chỉ thấy `name` + `description`, khi cần thì đọc `SKILL.md`, rồi gọi tool
`execute` chạy script mà SKILL.md chỉ định.

**Script chạy an toàn đến đâu** (`SkillScriptBackend` trong `skillops/agent.py`): tool `execute` chỉ chạy được
`python /skills/<skill>/scripts/<file>.py [tham số]`. Lệnh được tách bằng `shlex` và chạy thẳng, **không qua
shell** (`;`, `|`, `$( )` chỉ là chữ). Mọi lệnh khác bị từ chối. Script chạy với môi trường gần như rỗng (không
thấy biến của `.env`), có timeout (`agent.script_timeout_s`, mặc định 30 giây). Dù vậy script vẫn là code chạy trên
máy chủ: **ai đăng ký được skill vào kho thì coi như có quyền deploy code**.

Ba bản skill của ví dụ:

| Bản | Thay đổi | Điểm trên goldset 13 câu |
|---|---|---|
| `skills/v1` | 3 phòng: Tài chính - Kế toán, Tổ chức - Nhân sự, Văn phòng | 0.54 (trượt gate) |
| `skills/v2` | Thêm Phòng Kỹ thuật - CNTT và một số từ khóa | 0.92 (đạt) |
| `skills/v3` | `chuan_hoa.py` chuẩn hóa Unicode và gộp khoảng trắng | 1.0 (đạt) |

## A2. Vòng lặp phát triển

Chạy trong thư mục chứa `skillops.yaml` (hoặc đặt `SKILLOPS_CONFIG`):

```bash
cd examples/phan-loai-van-ban
export SKILLOPS_CONFIG=skillops.yaml
```

**1. Tạo bản mới** từ bản gần nhất:

```bash
cp -r skills/v3 skills/v4
```

**2. Sửa skill và goldset.** Tùy thay đổi mà sửa file tương ứng trong `skills/v4/phan-loai-van-ban/`:

| Muốn | Sửa |
|---|---|
| Thêm phòng, thêm / bớt từ khóa, đổi phòng mặc định | `assets/bang-dinh-tuyen.json` |
| Đổi cách xử lý (chuẩn hóa, chọn khi khớp nhiều phòng...) | `scripts/*.py` |
| Đổi quy trình, cách xử lý lỗi, định dạng đầu ra | `SKILL.md`, `assets/output-schema.json` |
| Thêm trường hợp cần chấm | `data/eval.jsonl` (goldset, dùng chung cho mọi bản) |
| Đổi cách chấm, ngưỡng | mục `eval:` trong `skillops.yaml` ([A3](#a3-chấm-điểm)) |
| Đổi model, system prompt | mục `agent:` ([A7](#a7-dùng-model-thật)) |

**3. Chấm thư mục trên máy** (chưa đăng ký gì vào kho):

```bash
skillops eval --skill skills/v4/phan-loai-van-ban     # in run_id; log có metric và gate_passed
```

Run có tag `eval_target=local` và bản sao thư mục skill (`skill_src/`). Mẫu chưa đạt được log
`WARNING eval.sample.wrong` kèm câu, đáp án và câu trả lời. Chưa đạt gate thì quay lại bước 2.

**4. Đăng ký và chấm chính thức** khi đã đạt:

```bash
V=$(skillops register --skill skills/v4/phan-loai-van-ban)   # version mới, status draft, stage=candidate
skillops eval --version "$V"                                 # tải đúng version đó về, chấm, gắn điểm lên tag
```

Điểm chính thức là điểm của **bản trong kho** (đã kiểm digest), không phải thư mục trên máy. `promote` chỉ tin
điểm này.

**5. Bàn giao** version `$V` cho người deploy ([A8](#a8-bàn-giao-cho-người-deploy)). Nếu chính bạn được phép
promote thì `skillops all --skill ...` làm cả bước 4 và promote.

## A3. Chấm điểm

### Goldset

Mỗi dòng một mẫu; cột `eval.input_field` đưa cho agent, cột `eval.expected_field` là đáp án (cả dòng được giữ
trong `case.row` để scorer tự viết dùng thêm cột khác):

```json
{"text": "Báo cáo sự cố phần mềm eOffice không gửi được văn bản", "label": "Phòng Kỹ thuật - CNTT"}
```

Đọc được `.jsonl`, `.json` (mảng object), `.csv`, `.parquet`. Thiếu cột input, thiếu cột đáp án (khi đã khai báo
`expected_field`), file rỗng hoặc đuôi lạ đều báo lỗi. Mẫu không có đáp án vẫn được các scorer không cần đáp án
chấm (`valid_json`, `json_schema`, scorer tự viết). Vài câu đầu của goldset còn được `deploy` dùng làm smoke
test ([B4](#b4-deploy-không-gián-đoạn-blue-green-canary)).

### Scorer

Metric của run = trung bình điểm các mẫu (bỏ mẫu không chấm được), tên metric là `name` của scorer.
`latency_p50_ms` luôn có.

| Loại | Spec trong YAML | Metric mặc định |
|---|---|---|
| `valid_json` | `valid_json` | `valid_json_rate` |
| `exact_match` | `{type: exact_match, output_key: don_vi, normalize: false}` | `accuracy` |
| `contains` | `{type: contains, output_key: ...}`: đáp án nằm trong câu trả lời | `contains` |
| `json_schema` | `{type: json_schema, schema: assets/output-schema.json}`: đường dẫn tính theo thư mục skill, hoặc schema inline | `schema_valid` |
| `custom` | `{type: custom, target: "module:Lop", args: {...}, name: ...}`: lớp kế thừa `Scorer` | `Lop.name` |
| `callable` | `{type: callable, target: "module:ham"}`: `ham(output, expected, case)` | tên hàm |
| `mlflow` | `{type: mlflow, scorer: Correctness, args: {...}, output_key: ...}` hoặc `target:` tới hàm `@scorer` | tên scorer |

`output_key`: chấm `output[output_key]` thay cho cả câu trả lời. Mọi loại đều nhận `name` để đặt tên metric.
`target` dạng `module:attr`; module nằm cạnh file YAML import được luôn.

Scorer tự viết (rút gọn từ `examples/phan-loai-van-ban/phan_loai_scorers.py`):

```python
from skillops.evaluation import Score, Scorer

class CoLyDo(Scorer):
    """1 nếu agent nêu được từ khóa đã khớp (không rơi vào đơn vị mặc định)."""

    name = "co_ly_do"

    def score(self, result, case):
        """result: AgentResult (text, output, valid_json, ...); case: EvalCase (inputs, expected, row)."""
        if result.output is None:
            return Score(0.0, "không phải JSON")
        return Score(1.0) if result.output.get("ly_do") else Score(0.0, "thiếu lý do")
```

`score` trả số trong [0, 1], `bool`, `Score(value, rationale)`, `"yes"`/`"no"`, `Feedback` của MLflow, hoặc
`None` (không chấm mẫu này). `setup(skill_dir)` được gọi một lần trước khi chấm một thư mục skill. Thêm type mới
dùng được trong YAML: `ScorerFactory().register("ten_type", LopScorer)`. Trong Python, `EvalConfig.scorers` nhận
luôn instance `Scorer`, hàm Python hoặc scorer của `mlflow.genai.scorers`.

Scorer của MLflow (LLM judge như `Correctness`, `Guidelines`) được gọi trực tiếp với
`inputs={"request": <input>}`, `outputs=<câu trả lời>`, `expectations={"expected_response": <đáp án>}`, không
cần trace; judge cần model và API key theo tài liệu MLflow.

Một scorer lỗi ở một mẫu (lỗi Python thông thường) chỉ làm mẫu đó không có điểm, kèm cảnh báo
`eval.scorer.failed` và lý do trong cột `<name>_rationale`; các scorer khác vẫn chấm.

### Gate và compare_metric

`gate`: metric nào cần đạt ngưỡng nào. Thiếu metric cũng tính là không đạt. Gate rỗng thì chỉ cần version đã
được chấm. `compare_metric`: khi đã có bản mang alias, bản mới **thấp hơn** theo metric này thì bị giữ lại
(bằng hoặc cao hơn thì thay). Bỏ trống thì đạt gate là thay. Người phát triển đặt gate trong YAML; `promote`
(luồng B) áp đúng gate đó.

## A4. Những gì được ghi lên MLflow

Mỗi lần chấm (`eval --skill`, `eval --version`, `all`) là **một run** trong experiment của config, tag
`eval_target = local | registry`. Run ghi đủ để trả lời "đã chấm bản nào, trên dữ liệu nào, chấm thế nào, và
API phục vụ nó ra sao", kể cả khi config hay code đổi sau đó.

**Params**

| Nhóm | Param |
|---|---|
| Skill | `skill_name`, `skill_version`, `skill_uri` (`local:<thư mục>` hoặc `skills:/<tên>/<n>`), `skill_dir` / `skill_registry_version`, `skill_digest` |
| Goldset | `eval_data`, `eval_data_digest` (sha256), `eval_size`, `eval_input_field`, `eval_expected_field` |
| Cách chấm | `model`, `agent_output`, `scorers`, `gate`, `compare_metric` |
| API | `api_class`, `api_invoke_path` |

**Metrics**: mỗi scorer một metric (tên = `name`), cộng `latency_p50_ms`.

**Artifacts**

| Đường dẫn | Nội dung |
|---|---|
| `eval/results.json` | Bảng từng mẫu: `inputs`, `expected`, `output`, `valid_json`, `latency_ms`, điểm từng scorer, `<scorer>_rationale` |
| `eval/recipe.json` | **Công thức chấm**: goldset (đường dẫn, digest, cột), agent (model, system prompt, timeout, output), từng scorer (lớp, tham số, file nguồn), spec scorer gốc trong YAML, gate, compare_metric |
| `eval/scorers/*.py` | Mã nguồn scorer tự viết (`custom`, `callable`); scorer có sẵn của skillops / MLflow không cần lưu |
| `eval/dataset/<file>` | Bản sao goldset; run cũng có mục **Datasets** (`mlflow.log_input`, context `eval`). Tắt: `eval.log_dataset: false` |
| `api/spec.json` | **Cách dựng API**: lớp API, lớp base, title, `invoke_path`, route base, danh sách route |
| `api/openapi.json` | OpenAPI đầy đủ của app: schema request / response của từng route |
| `api/src/*.py` | Mã nguồn lớp API tùy biến (`api.class`) |
| `logs/eval.log` | Log của lần chấm (đã gắn `run_id`, `skill_uri`) |
| `skill_src/` | Chỉ với eval local (`log_source: true`): nội dung thư mục skill lúc chấm |

Mô tả API được dựng bằng cách lắp app (không chạy server, không tải skill). Thiếu extra `[api]` hoặc
`api.class` lỗi thì run vẫn được ghi, chỉ thiếu phần `api/` (cảnh báo `eval.api_spec.skipped`).

**Tag trên skill version**: `register` gắn `skill_version`, `source_dir`, `stage=candidate`, `api_class`;
`eval --version` gắn mọi metric (làm tròn 4 chữ số) và `eval_run_id` (trỏ về run ở trên); `promote` gắn `stage`.

So sánh các run bằng Python:

```python
import mlflow
runs = mlflow.search_runs(experiment_names=["skill-phan-loai-van-ban"], order_by=["metrics.accuracy DESC"])
print(runs[["params.skill_uri", "metrics.accuracy", "metrics.valid_json_rate"]])
recipe = mlflow.artifacts.load_dict(f"runs:/{runs.run_id[0]}/eval/recipe.json")
```

## A5. Viết API cho skill

Người phát triển quyết định **API trả lời người dùng thế nào**; người deploy chỉ chạy nó. API là phần base nằm
trong skillops (`skillops.api.SkillAPI`, cần extra `[api]`). Người dùng chỉ **kế thừa và dùng hook**; phần base
luôn có và không ghi đè được (ghi đè `build`, `_lifespan`, `_health`, `_heartbeat`... báo `TypeError` ngay khi
định nghĩa lớp):

- **lifespan**: khi khởi động nạp bản đang mang alias, hoặc đúng version được ghim nếu tiến trình do `deploy`
  dựng (`SkillService`, kiểm digest khi tải); tiến trình do `deploy` dựng còn gửi heartbeat vào Redis;
- **middleware**: mỗi request một `request_id` (lấy header `X-Request-ID` nếu có, trả lại trong response), gắn
  vào mọi dòng log, log `http.request`;
- **route**: `GET /health` (version, digest, `deployment_id` đang phục vụ), `POST /admin/reload` (nạp lại bản
  mang alias; tiến trình ghim version trả `409`), `POST {invoke_path}` (gọi skill, mặc định `/v1/invoke`).

| Hook | Mặc định | Dùng để |
|---|---|---|
| `title` | `"SkillOps API"` | Tên app |
| `invoke_path` | `"/v1/invoke"` | Đường dẫn route gọi skill (không được trùng route base) |
| `request_model` | `None`: model một trường chuỗi tên `eval.input_field` | Body của request (phải có trường đó nếu tự khai báo) |
| `response_model` | `InvokeResponse` (`output`, `raw`, `valid_json`, `skill_version`) | Body trả về; `None` để không kiểm |
| `to_input(req)` | lấy trường `eval.input_field` | Body → văn bản đưa cho agent |
| `to_response(result)` | trả nguyên kết quả `SkillService.invoke` | Kết quả → body trả về |
| `extra_routes(router)` | không thêm | Thêm route riêng (trùng route base → `ValueError`) |
| `on_startup()`, `on_shutdown()` | không làm gì | Việc riêng khi bật / tắt |
| `smoke_request(cfg, text)` (classmethod) | `{eval.input_field: text}` | Body `deploy` gửi khi smoke test bản mới; đổi khi `request_model` khác mặc định |

Response nên giữ trường `skill_version`: smoke test của `deploy` dùng nó để chắc API mới phục vụ đúng version.

API của ví dụ (`examples/phan-loai-van-ban/classify_api.py`):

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

Khai báo `api: {class: "classify_api:ClassifyAPI"}` trong YAML (file `classify_api.py` nằm cạnh YAML). Lớp
trong `api.class` phải kế thừa `SkillAPI` (không thì lệnh thoát mã 2). Thử API trên máy với bản đang mang alias:

```bash
skillops serve --port 8000
curl localhost:8000/health
curl -X POST localhost:8000/v1/classify -H 'Content-Type: application/json' \
  -d '{"text":"Báo cáo sự cố phần mềm eOffice không gửi được văn bản"}'
```

Mỗi lần chấm đã ghi `api/spec.json` và `api/openapi.json` vào run ([A4](#a4-những-gì-được-ghi-lên-mlflow)), nên
người deploy xem được API của version sẽ ship trông thế nào trước khi deploy. Văn bản người dùng gửi lên chỉ được
ghi độ dài ở mức INFO (`text_len`), nội dung rút gọn chỉ có ở DEBUG.

## A6. Python API

```python
from skillops import ConfigLoader, SkillOps

cfg = ConfigLoader().load("examples/phan-loai-van-ban/skillops.yaml")
ops = SkillOps(cfg)

run_id = ops.eval_local("skills/v3/phan-loai-van-ban")   # đường dẫn tương đối theo thư mục của YAML
v = ops.register("skills/v3/phan-loai-van-ban")
ops.eval_version(v)
ops.promote(v)                                           # True nếu lên alias
ops.run_all("skills/v3/phan-loai-van-ban")               # register + eval + promote
```

Tạo config không cần YAML, hoặc đổi vài trường:

```python
from skillops import EvalConfig, SkillConfig, SkillOpsConfig

cfg = SkillOpsConfig(skill=SkillConfig("x"), eval=EvalConfig(dataset="gold.csv"))
strict = cfg.with_overrides(eval={"gate": {"accuracy": 0.95}})
cfg = ConfigLoader().load("skillops.yaml", overrides={"agent": {"model": "anthropic:claude-sonnet-4-5"}})
```

Chấm mà không cần MLflow (notebook, test):

```python
from skillops import Evaluator, SkillAgent

ev = Evaluator(cfg)
rows, metrics = ev.score_cases(SkillAgent("path/to/skill", cfg.agent), ev.load_cases())
ev.gate.failures(metrics)      # [] nếu đạt gate
```

**Singleton.** `SkillOps`, `Evaluator`, `SkillRegistry`, `SkillService`, `SkillAPI`, `Deployer`, `StateStore`,
`Gateway` giữ một config: lần đầu tạo với `cfg`, lần sau gọi không tham số (hoặc cùng config) trả về đúng instance
đó; gọi với config **khác** thì báo `RuntimeError`, muốn đổi thì `SkillOps.reset()` (hoặc
`ConfigSingleton.reset_all()`) rồi tạo lại. `ConfigLoader`, `ScorerFactory`, `GoldsetLoader`, `ModelFactory`,
`SkillAPIFactory`, `LogManager`, `SkillOpsCLI` là singleton thường. Muốn thay registry/evaluator (ví dụ bản giả
khi test): `SkillOps(cfg, registry=..., evaluator=...)`.

## A7. Dùng model thật

Mặc định `agent.model: offline` dùng **model giả lập** (`skillops/offline_model.py`), không cần API key: nó làm
đúng các bước của agent thật (đọc `SKILL.md`, gọi `execute` chạy script mà SKILL.md chỉ tới, trả kết quả), nên
sửa SKILL.md, script hay `assets/` thì điểm đổi thật. Dùng model thật:

```bash
SKILL_MODEL=anthropic:claude-sonnet-4-5     # trong .env; YAML đọc qua ${SKILL_MODEL:-offline}
ANTHROPIC_API_KEY=<key>
```

Tên model là tên model LangChain dạng `<provider>:<model>`, được chuyển nguyên cho deepagents
(`ModelFactory().create(name)`). Param `model` của mỗi run cho biết lần chấm đó dùng model nào. Máy chạy API ở
luồng B cũng cần đúng `SKILL_MODEL` và API key đó.

## A8. Bàn giao cho người deploy

Trước khi bàn giao version `n`:

- [ ] `skillops eval --version n` đã chạy, đạt gate (log `eval.done ... gate_passed=true`).
- [ ] Thay đổi của `skillops.yaml` (scorer, gate, `api:`) và module đi kèm (`classify_api.py`,
      `phan_loai_scorers.py`, goldset) đã được commit: người deploy chạy với **đúng file config đó**.
- [ ] Đổi API (route, body) thì báo trước cho bên gọi API; xem `api/openapi.json` trong run.
- [ ] Gửi số version `n` (và link run `eval_run_id` trên MLflow nếu cần).

Người deploy **không cần** thư mục `skills/`: API tải skill từ kho theo version.

---

# Phần B. Luồng ship lên prod

Dành cho người deploy / vận hành, hoặc CI. Đầu vào là **version `n`** đã chấm ([A8](#a8-bàn-giao-cho-người-deploy)).
Cần cài `pip install -e ".[api,deploy]"`, MLflow server và Redis.

```mermaid
flowchart LR
    V["version n<br/>(đã chấm)"] --> P{"skillops promote<br/>--version n"}
    P -->|"đạt gate"| PR["@prod = n"]
    P -->|"trượt"| X["giữ draft, báo người phát triển"]
    PR --> D["skillops deploy<br/>bluegreen | canary"]
    D -->|"API mới đạt"| L["gateway → API n<br/>API cũ tắt"]
    D -.->|"không đạt"| K["bản cũ vẫn phục vụ<br/>mã thoát 1"]
    L --> S["skillops status"]
    L -.->|"có vấn đề"| RB["skillops rollback"]
```

## B1. Chuẩn bị hạ tầng

| Thành phần | Dùng để | Trong ví dụ (`docker-compose.yml`) |
|---|---|---|
| MLflow tracking server (`--serve-artifacts`) | Skill Registry, run chấm điểm | `mlflow`, http://localhost:5001 |
| Postgres + kho file S3 | Lưu dữ liệu của MLflow | `postgres`, `minio` (http://localhost:9001) |
| Redis | Trạng thái service: routing của gateway, các tiến trình API, heartbeat, khóa | `redis`, `localhost:6379` |
| Máy chạy gateway + API | `skillops gateway`, `skillops deploy` bật tiến trình API trên chính máy này | máy của bạn |

```bash
docker compose up -d
cp .env.example .env          # MLFLOW_TRACKING_URI, MinIO, REDIS_URL, SKILL_MODEL + API key...
```

Máy chạy gateway và API cần: skillops (`[api,deploy]`), **file config của skill** (`skillops.yaml`) cùng module
đi kèm (`classify_api.py`, goldset cho smoke test), `.env` trỏ tới MLflow và Redis. **Không cần** thư mục
`skills/`: API tải đúng version từ kho (MLflow kiểm digest). Đổi bản skill, kể cả đổi script, không cần build lại.

## B2. Xét duyệt: promote

```bash
skillops promote --version 8
```

`promote` đọc điểm đã chấm ở luồng A và lần lượt kiểm:

| Kết quả | Dòng log | Mã thoát |
|---|---|---|
| Chưa được chấm (không có tag của metric trong gate, hoặc `eval_run_id` khi gate rỗng) | `ERROR promote.no_eval` | 1 |
| Không đạt gate: giữ `draft`, gắn `stage=rejected` | `WARNING promote.rejected` | 1 |
| Đạt nhưng kém bản đang mang alias theo `compare_metric`: giữ nguyên | `WARNING promote.kept_current` | 1 |
| Đạt: version 8 thành `active`, `stage=prod`, gắn `@prod`; bản cũ thành `deprecated`, `stage=archived` | `INFO promote.done` | 0 |

Promote lại bản đang mang alias không đổi gì. **`promote` không đổi API đang chạy**: nó chỉ chuyển alias trong
kho; phải `deploy` (B4) thì người dùng mới nhận bản mới.

| Status | Khi nào | Tag `stage` |
|---|---|---|
| `draft` | vừa đăng ký, hoặc trượt gate | `candidate` / `rejected` |
| `active` | đang mang alias | `prod` |
| `deprecated` | bị bản mới thay | `archived` |

Xem kho bằng lệnh của MLflow (cần biến của `.env`: `set -a; source .env; set +a`):

```bash
mlflow skills search-versions skills:/phan-loai-van-ban
mlflow skills get-version skills:/phan-loai-van-ban@prod --output json
```

## B3. Gateway

Client **không gọi thẳng API** mà gọi gateway. Gateway đọc routing trong Redis ở **mỗi request** rồi chuyển tới bản
đang phục vụ, nên đổi bản không cần khởi động lại gateway. Bật một lần (chạy nền, service của hệ thống, hoặc một
Terminal riêng):

```bash
skillops gateway                  # deploy.gateway_host:deploy.gateway_port (mặc định 0.0.0.0:8000)
curl localhost:8000/gateway/health
```

| Route của gateway | Dùng để |
|---|---|
| `GET /gateway/health` | Gateway còn sống, routing đang dùng |
| `GET /gateway/status` | Như `skillops status` |
| mọi đường dẫn khác | Chuyển nguyên (method, query, body, header, `X-Request-ID`) tới API phía sau |

Header `X-Upstream-Deployment`, `X-Upstream-Version` trong câu trả lời cho biết bản nào đã trả lời:

```bash
curl -i -X POST localhost:8000/v1/classify -H 'Content-Type: application/json' \
  -d '{"text":"Báo cáo sự cố phần mềm eOffice không gửi được văn bản"}'
# X-Upstream-Deployment: v3-1a2b3c
# X-Upstream-Version: 3
# {"don_vi":"Phòng Kỹ thuật - CNTT","ly_do":"sự cố, phần mềm","skill_version":3}
```

Chưa có bản nào phục vụ thì gateway trả `503`. Kết nối tới một bản bị từ chối (bản canary vừa chết, bản cũ vừa
tắt) thì gateway thử lại một lần sang bản stable mới nhất; vẫn không được thì `502`. Redis gặp sự cố thì gateway
vẫn chuyển request theo routing đọc được lần cuối.

## B4. Deploy không gián đoạn (blue-green, canary)

```bash
skillops deploy                           # version @prod, chiến lược deploy.strategy
skillops deploy --strategy canary         # ghi đè chiến lược cho lần này
skillops deploy --version 7               # một version cụ thể thay vì @prod
```

Mỗi version được đóng gói thành **một tiến trình API riêng**: `skillops serve` ghim version đó, cổng trong
`deploy.api_port_range`, chỉ mở `127.0.0.1` cho gateway:

```mermaid
flowchart TB
    C["Client"] -->|"POST /v1/classify"| G["Gateway :8000"]
    subgraph APIS["Tiến trình API: mỗi version một tiến trình, chỉ mở cho máy nội bộ"]
        direction LR
        OLD["API v2 · bản đang chạy<br/>cổng 8101 · ghim version 2"]
        NEW["API v3 · bản mới<br/>cổng 8102 · ghim version 3"]
    end
    G -->|"stable: phần traffic còn lại"| OLD
    G -.->|"canary: x% traffic"| NEW
    G -->|"mỗi request: đọc routing,<br/>đếm request đang chạy và lỗi"| R[("Redis<br/>trạng thái service")]
    OLD -.->|"heartbeat 5s"| R
    NEW -.->|"heartbeat 5s"| R
    D["skillops deploy"] -->|"① bật, health check, smoke test"| NEW
    D -->|"② đổi routing"| R
    D -->|"③ chờ request cũ xong, tắt"| OLD
```

Đọc sơ đồ:

- **Đường request**: Client → Gateway → API. Gateway hỏi Redis xem bản nào đang nhận traffic rồi chuyển tiếp.
  Với `bluegreen` không có nhánh canary: toàn bộ traffic đi tới một bản.
- **Đường triển khai**: lệnh `deploy` chạy theo thứ tự ① → ② → ③. Bản mới hỏng ở ① thì dừng luôn, không có ② và ③.
- **Heartbeat** (nét đứt tới Redis): mỗi API tự báo còn sống. `status` dùng nó để phát hiện API đã chết.

`deploy` làm lần lượt:

| Bước | Làm gì | Hỏng thì |
|---|---|---|
| 1. Khóa | Lấy khóa `lock:rollout` trong Redis: mỗi lúc chỉ một lần triển khai | Từ chối, mã thoát 1 |
| 2. Đóng gói | Bật `python -m skillops --config <file> serve` ghim version đích, log ra `<deploy.log_dir>/<deploy_id>.log` | Tắt API mới, routing giữ nguyên, mã thoát 1 |
| 3. Health check | Chờ `GET /health` trả đúng **`deployment_id`, version và digest** như trong kho, tối đa `deploy.health_timeout_s` | Như trên |
| 4. Smoke test | Gọi thẳng `POST {invoke_path}` của API mới với `deploy.smoke_samples` câu đầu của goldset; phải `200` và đúng `skill_version` (nếu response có trường này) | Như trên |
| 5. Chuyển traffic | `bluegreen`: 100% một lần. `canary`: lần lượt theo `deploy.canary.steps` (mặc định 10% → 50% → 100%), mỗi bước chờ `step_interval_s`, theo dõi tỉ lệ lỗi | Canary lỗi vượt `max_error_rate` (khi đã có `min_requests` request) hoặc tiến trình chết: rút traffic về bản cũ, tắt API mới, mã thoát 1 |
| 6. Drain | Bản cũ ra khỏi routing; chờ các request gateway đang chuyển tới nó chạy xong (tối đa `deploy.drain_timeout_s`) | Hết giờ thì vẫn tắt, ghi `WARNING deploy.drain.timeout` |
| 7. Tắt API cũ | SIGTERM cả nhóm tiến trình (uvicorn tắt êm), quá 10 giây thì SIGKILL | |

Kết quả in JSON ra stdout: `{"ok": true, "version": 3, "deploy_id": "v3-1a2b3c", "message": "đã triển khai"}`.

Nguyên tắc: **bản mới chưa đạt thì bản cũ không bị đụng tới.** Routing chỉ đổi sau khi bản mới qua bước 3 và 4.
Bản đang phục vụ đúng version đích thì `deploy` không làm gì. Lần đầu triển khai (chưa có bản cũ) hoặc khi bản cũ
không còn trả lời thì `canary` được chuyển thẳng 100%, vì chia traffic với một bản đã chết chỉ sinh lỗi.

| Khóa `deploy:` | Mặc định | Nghĩa |
|---|---|---|
| `redis_url` | `redis://localhost:6379/0` | Redis giữ trạng thái service |
| `strategy` | `bluegreen` | `bluegreen` hoặc `canary` (`--strategy` ghi đè) |
| `gateway_host`, `gateway_port` | `0.0.0.0`, `8000` | Địa chỉ gateway |
| `api_port_range` | `8101-8199` | Cổng cho các tiến trình API |
| `canary.steps` | `[10, 50, 100]` | % traffic qua bản mới, tăng dần, bước cuối luôn là 100 |
| `canary.step_interval_s` | `30` | Mỗi bước chờ bao lâu (giây) |
| `canary.max_error_rate`, `canary.min_requests` | `0.05`, `5` | Ngưỡng lỗi (5xx, không kết nối được) và số request tối thiểu để xét |
| `health_timeout_s` | `120` | Chờ API mới sẵn sàng |
| `smoke_samples` | `3` | Số câu đầu của goldset dùng smoke test (không đọc được goldset: một câu mẫu) |
| `drain_timeout_s` | `30` | Chờ request đang chạy trên bản cũ |
| `log_dir` | `logs` | Log của từng tiến trình API, tính theo thư mục chứa YAML |

Tiến trình API do `deploy` dựng được ghim version (biến `SKILLOPS_PIN_VERSION`, `SKILLOPS_DEPLOYMENT_ID` do
launcher đặt, không đặt tay): không đi theo alias, `POST /admin/reload` trả `409`. Đổi bản luôn bằng `deploy`.

## B5. Rollback

```bash
skillops rollback                 # chiến lược deploy.strategy; --strategy để ghi đè
```

Dựng lại version phục vụ ngay trước bản hiện tại (`previous_version` trong Redis) theo đúng các bước của
`deploy`, vì API của bản cũ đã bị tắt. Lệnh này **không đổi alias** `@prod`, nên `status` cảnh báo "`@prod` là vN
nhưng đang phục vụ vM". Muốn chốt việc quay lại trong kho thì chuyển alias (không qua gate):

```bash
set -a; source .env; set +a
mlflow skills set-alias skills:/phan-loai-van-ban --alias prod --version 7
```

Hoặc deploy thẳng một version cụ thể: `skillops deploy --version 7`.

## B6. Theo dõi: status

```bash
skillops status                       # JSON ra stdout
curl localhost:8000/gateway/status    # cùng nội dung, hỏi qua gateway
```

| Mục | Nội dung |
|---|---|
| `prod_version` | Version `@prod` đang trỏ tới trong kho (MLflow tắt thì `null`, các mục khác vẫn có) |
| `routing` | Bản `stable` và `canary` đang nhận traffic, tỉ lệ canary, `previous_version` |
| `rollout` | Lần triển khai gần nhất: chiến lược, từ/tới version, giai đoạn (`launch`, `health`, `smoke`, `canary`, `switch`, `drain`, `done`, `failed`), lỗi |
| `deployments` | Các API đang chạy: trạng thái, pid, tiến trình còn sống không, heartbeat cuối, số request đang chạy, số request / lỗi, kết quả gọi `/health` ngay lúc đó |
| `history` | Vài bản đã tắt hoặc hỏng gần nhất |
| `warnings` | Bất thường cần xử lý: chưa có bản nào phục vụ, bản stable không trả lời, mất heartbeat, bản đang phục vụ khác `@prod`, đang có lần triển khai chạy |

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

Mọi key trong Redis có tiền tố `skillops:<skill.name>:`:

| Key | Kiểu | Ai ghi | Nội dung |
|---|---|---|---|
| `routing` | hash | `deploy` | `stable`, `canary` (deploy_id, url, version), `canary_weight`, `previous_version` |
| `deploy:<id>` | hash | `deploy` | Một tiến trình API: version, digest, cổng, pid, trạng thái, thời điểm bật/tắt, lỗi |
| `deploys` | set | `deploy` | Các deploy_id đã biết |
| `alive:<id>` | string, hết hạn sau 15 giây | chính API, 5 giây một lần | Heartbeat: còn key là API còn sống |
| `inflight:<id>`, `req:<id>`, `err:<id>` | counter | gateway | Request đang chạy (cho drain), tổng request và số lỗi (cho canary) |
| `rollout` | hash | `deploy` | Lần triển khai gần nhất |
| `lock:rollout` | string, có hạn | `deploy` | Khóa: mỗi lúc một lần triển khai |
| `events` | stream (giữ ~1000) | `deploy` | Lịch sử sự kiện triển khai |

```bash
docker exec skillops_redis redis-cli XREVRANGE skillops:phan-loai-van-ban:events + - COUNT 10
```

Redis gặp sự cố thì gateway vẫn chuyển request theo routing đọc được lần cuối, API vẫn phục vụ (chỉ mất
heartbeat); riêng `deploy`, `rollback` và `status` không chạy được cho tới khi Redis trở lại.

## B7. Chế độ một tiến trình

Không gateway, không Redis: dùng khi chạy thử nhanh hoặc khi đã có hạ tầng khác lo việc chuyển traffic. API tự
đi theo alias:

```bash
skillops serve --port 8000                    # api.host / api.port trong YAML
# có bản @prod mới thì nạp lại tại chỗ, các request đang xử lý vẫn dùng bản cũ cho tới khi xong:
curl -X POST localhost:8000/admin/reload
# chạy bằng uvicorn: vẫn đi qua factory của skillops, config lấy từ SKILLOPS_CONFIG
SKILLOPS_CONFIG=skillops.yaml uvicorn skillops.api:SkillAPIFactory.factory --factory --host 0.0.0.0 --port 8000
```

Có nhiều instance thì phải gọi reload trên từng instance và không có trạng thái chung nào cho biết instance nào
đang chạy bản nào: đó là lý do có gateway và Redis ở B3–B6. `api.port` và `deploy.gateway_port` cùng mặc định
8000, nên không chạy hai chế độ cùng lúc trên một máy.

## B8. Đưa vào CI/CD

Mọi lệnh có mã thoát rõ ràng và stdout chỉ in kết quả, nên ghép thẳng vào pipeline. Ví dụ một job ship sau khi
người phát triển bàn giao version `$V`:

```bash
set -e
export SKILLOPS_CONFIG=examples/phan-loai-van-ban/skillops.yaml
skillops promote --version "$V"                  # mã 1: không đạt gate / kém bản đang chạy → dừng
skillops deploy --strategy canary                # mã 1: bản mới không đạt → bản cũ vẫn phục vụ, dừng
skillops status | python -c 'import json,sys; w=json.load(sys.stdin)["warnings"]; sys.exit(1 if w else 0)'
```

Job chạy trên máy (hoặc runner) đứng cạnh gateway, vì `deploy` bật tiến trình API trên chính máy chạy lệnh. Kiểm
chuẩn code của repo do GitHub Actions lo ([C2](#c2-chuẩn-code-và-ci)).

## B9. Lưu ý khi ra môi trường thật

- `/admin/reload` của API và `/gateway/status` **không có xác thực**: đặt sau mạng nội bộ hoặc thêm lớp bảo vệ
  trước khi mở ra ngoài. Tiến trình API chỉ mở `127.0.0.1`; chỉ gateway nhận request từ ngoài.
- `deploy` bật tiến trình API trên chính máy chạy lệnh. Chạy nhiều máy hay trên Kubernetes thì bước "đóng gói"
  sẽ là container (thay `ProcessLauncher`), còn gateway, Redis và các bước kiểm tra giữ nguyên.
- Script trong skill là code chạy trên máy chủ API ([A1](#a1-một-skill-gồm-những-gì)): giới hạn ai được
  `register` và `promote`.
- Các lời gọi API của người dùng hiện không được ghi lên MLflow.

---

# Phần C. Phát triển thư viện skillops

Dành cho người sửa chính thư viện (không phải người dùng thư viện).

## C1. Kiến trúc code

| File | Nội dung |
|---|---|
| `skillops/config.py` | Dataclass config (`SkillOpsConfig`, `MlflowConfig`, `SkillConfig`, `AgentConfig`, `EvalConfig`, `ApiConfig`, `DeployConfig`, `CanaryConfig`, `LogConfig`), `RolloutStrategy`, `ConfigLoader` |
| `skillops/agent.py` | `SkillScriptBackend`, `ModelFactory`, `AgentResult`, `SkillAgent` |
| `skillops/offline_model.py` | Model giả lập |
| `skillops/registry.py` | `SkillRegistry`: thao tác với Skill Registry |
| `skillops/evaluation/` | `dataset.py` (goldset), `scorers.py`, `gate.py`, `runner.py` (`Evaluator`), `recipe.py` (ghi công thức chấm + mô tả API) |
| `skillops/pipeline.py` | `SkillOps`: register / eval / promote |
| `skillops/service.py` | `SkillService`: giữ agent của bản mang alias (hoặc version được ghim) |
| `skillops/api.py` | `SkillAPI` (base), `SkillAPIFactory` |
| `skillops/deploy/` | `runtime.py` (`DeployRuntime`: version ghim), `state.py` (`StateStore`: Redis), `launcher.py` (`ProcessLauncher`), `checks.py` (health, smoke, canary), `deps.py`, `deployer.py` (`Deployer`), `status.py`, `gateway.py` (`Gateway`, `GatewayApp`) |
| `skillops/cli.py`, `__main__.py` | `SkillOpsCLI`: lệnh `skillops` |
| `skillops/utils/` | `log.py` (chuẩn log), `singleton.py`, `imports.py` (`ObjectImporter`: nạp `module:attr`) |
| `examples/phan-loai-van-ban/` | Ví dụ: `skillops.yaml`, `skills/v1..v3`, `data/eval.jsonl`, `phan_loai_scorers.py`, `classify_api.py`, `run_demo.sh` |
| `tests/` | pytest, không cần MLflow server, Redis hay API key (registry / evaluator / mlflow / Redis / tiến trình API giả lập) |
| `setup.py`, `MANIFEST.in`, `requirements*.txt` | Đóng gói |
| `pyproject.toml`, `.flake8`, `Makefile` | Cấu hình công cụ, lệnh `make` |
| `.github/workflows/python_package.yaml` | CI |
| `docker-compose.yml`, `.env.example` | MLflow + Redis cho ví dụ, mẫu file `.env` |

`skillops.deploy` không import gì lúc nạp package: `skillops.api` dùng `deploy.runtime` mà không kéo theo redis,
nên người phát triển skill không cần extra `[deploy]`.

## C2. Chuẩn code và CI

**Chuẩn code** (áp dụng cho mọi file Python, kể cả test, ví dụ và script của skill):

- Thành phần dùng chung là **singleton** (`metaclass=Singleton` / `ConfigSingleton`), logic đặt trong lớp, hạn
  chế hàm rời. Dataclass giá trị (config, `AgentResult`, `Score`, `DeployResult`), scorer, `SkillAgent` (mỗi skill
  một agent) và lớp con thuộc về một singleton (`RolloutChecks`, `StatusReport`, `TrafficCounters`) cố ý không
  phải singleton. Script trong skill là chương trình độc lập agent chạy, giữ dạng hàm.
- Mỗi dòng tối đa **88 ký tự**; mỗi file tối đa **800 dòng**.
- **Mọi module, lớp, hàm, phương thức** (kể cả private, `__init__`, hàm test) có docstring.
- Không tắt kiểm tra bằng comment: không `# noqa`, `# pylint: disable`, `# type: ignore`. Bắt lỗi theo danh sách
  lỗi cụ thể, không `except Exception` trừ chỗ dọn dẹp / ghi log rồi ném lại.

```bash
make style    # black + isort (88 ký tự) và flake8
make test     # flake8 + mypy + pytest + pylint (phải 10/10); script của từng bản skill được mypy/pylint riêng
make clean    # xóa cache
```

pylint chỉ tắt toàn cục 3 cảnh báo, ghi trong `pyproject.toml`: `too-few-public-methods`,
`import-outside-toplevel` (import trễ có chủ đích: mlflow, deepagents, uvicorn, redis nặng) và
`redefined-outer-name` (cách dùng fixture của pytest).

**CI** (`.github/workflows/python_package.yaml`) chạy cho **mọi pull request** (vào bất kỳ nhánh nào), mỗi push
vào `main`, và chạy tay được (`workflow_dispatch`); Python 3.11:

| Bước | Kiểm |
|---|---|
| Check line count | Mỗi file trong repo tối đa `MAX_LINES=800` dòng (trừ README, `*.md`, goldset `*.jsonl`) |
| Check lines of code changes | Tổng số dòng thêm + xóa so với nhánh đích của PR (push: so với `main`) tối đa `MAX_CHANGE_LINES=1500` (không tính `examples/`, `*.md`); vượt thì tách PR |
| Check no suppressed lint | Không có `# noqa`, `# pylint: disable`, `# type: ignore` trong file `.py` |
| Install dependencies | `make venv` (uv, cài `-e ".[api,deploy,dev]"`) |
| Định dạng | isort, black, YAML hợp lệ, cuối file, khoảng trắng cuối dòng |
| Make test | `make flake8`, `make mypy`, `make pytest`, `make pylint` |

## C3. Chuẩn log

Cài đặt trong `skillops/utils/log.py`.

1. **Không dùng `print`** để ghi log; lấy logger bằng `LogManager().get_logger(__name__)`. CLI chỉ in kết quả lệnh
   ra stdout, log ra stderr.
2. **Mỗi dòng log là một sự kiện**: `log.info("eval.done", "Chấm điểm xong", accuracy=1.0)`. Tên sự kiện
   `<miền>.<hành động>[.<kết quả>]`, chữ thường không dấu; tên trường `snake_case`.
3. **Mức log**: DEBUG chi tiết để gỡ lỗi; INFO mốc nghiệp vụ; WARNING bất thường nhưng vẫn chạy tiếp; ERROR thao
   tác thất bại (`log.exception` trong khối `except` để kèm traceback).
4. **Trường chung** cho mọi dòng trong một phạm vi: `with LogManager.bind_context(request_id=...):`. Mỗi lần
   chấm có `run_id` + `skill_uri`, mỗi request API có `request_id`, mỗi lần triển khai có `rollout_version` +
   `deploy_id`.
5. **Đo thời gian**: `with log.duration("skill.pull", version=7) as f:` sinh `skill.pull` kèm `duration_ms`, lỗi
   thì sinh `skill.pull.failed` (ERROR, kèm traceback) rồi ném lại lỗi.
6. **Bảo vệ dữ liệu**: trường có tên chứa `password`, `secret`, `token`, `api_key`, `access_key`,
   `authorization` bị che thành `***`. Văn bản người dùng: INFO chỉ ghi độ dài. Câu trong goldset không phải dữ
   liệu người dùng nên `eval.sample.wrong` ghi đủ nội dung.
7. **Thư viện ngoài** (mlflow, urllib3, langchain...) chỉ hiện từ WARNING, cùng định dạng.
8. Điểm vào mới (CLI, worker) gọi `LogManager().setup(level, fmt)` một lần lúc khởi động.

`LOG_FORMAT=text` (mặc định), cột ngăn cách bằng ` | `, có màu khi in ra terminal (`NO_COLOR=1` tắt,
`FORCE_COLOR=1` ép bật; file log không bao giờ có màu):

```
2026-12-10T10:35:21.302+07:00 | INFO    | skillops.evaluation.runner | eval.done | run_id=4a60… accuracy=1.0 total=13 gate_passed=true | Chấm điểm xong
```

`LOG_FORMAT=json`: mỗi dòng một JSON (`ts`, `level`, `logger`, `event`, `message` và các trường) để đưa vào hệ
thống gom log. Xem từng bước của agent: `LOG_LEVEL=DEBUG skillops eval --skill ...`.

| Sự kiện | Mức | Ý nghĩa |
|---|---|---|
| `pipeline.start`, `pipeline.failed`, `pipeline.config.invalid` | INFO / ERROR | Bắt đầu lệnh CLI / lệnh lỗi / config lỗi (mã thoát 2) |
| `eval.start`, `eval.done` | INFO | Bắt đầu, kết thúc một lần chấm (metric, `gate_passed`) |
| `eval.sample`, `eval.sample.wrong` | DEBUG / WARNING | Một mẫu đạt / chưa đạt |
| `eval.scorer.failed` | WARNING | Scorer lỗi ở một mẫu |
| `eval.recipe.logged`, `eval.api_spec.skipped` | DEBUG / WARNING | Đã ghi công thức chấm / không mô tả được API |
| `promote.done`, `promote.rejected`, `promote.kept_current`, `promote.no_eval` | INFO / WARNING / ERROR | Kết quả xét duyệt |
| `skill.name.mismatch` | WARNING | Tên trong SKILL.md khác `skill.name` |
| `registry.register`, `registry.pull`, `registry.tags.set`, `registry.status.set`, `registry.alias.set`, `registry.alias.missing` | INFO / DEBUG | Thao tác với kho |
| `agent.build`, `agent.invoke`, `agent.output.invalid_json`, `agent.build.invalid_skill` | DEBUG / WARNING / ERROR | Dựng agent, một lần agent trả lời |
| `skill.script.run`, `skill.script.failed`, `skill.script.denied`, `skill.script.timeout` | DEBUG / WARNING / ERROR | Chạy script của skill |
| `model.offline.step`, `model.offline.no_script` | DEBUG / WARNING | Model giả lập |
| `service.reload`, `service.invoke`, `service.invoke.input` | INFO / DEBUG | API nạp skill, một lần gọi skill |
| `http.request`, `http.request.failed`, `api.startup`, `api.shutdown` | INFO / WARNING / ERROR | Request HTTP, API bật / tắt |
| `api.heartbeat.failed`, `api.heartbeat.recovered` | WARNING / INFO | API không gửi được / gửi lại được heartbeat vào Redis |
| `deploy.start`, `deploy.launch`, `deploy.health.ok`, `deploy.smoke.ok`, `deploy.switch`, `deploy.done` | INFO | Các bước của một lần triển khai |
| `deploy.canary.step`, `deploy.canary.ok`, `deploy.canary.low_traffic`, `deploy.canary.skipped` | INFO / WARNING | Từng bước canary |
| `deploy.failed`, `deploy.skip`, `deploy.rollback`, `deploy.drain.timeout`, `deploy.stop`, `deploy.stop.kill`, `deploy.stop.skipped`, `deploy.undeploy` | ERROR / INFO / WARNING | Hỏng, bỏ qua, quay lại, tắt API |
| `deploy.refused`, `rollback.refused` | ERROR | Bị khóa / không có version để deploy, rollback (mã thoát 1) |
| `state.routing.set`, `state.deploy.status`, `state.lock.lost` | INFO / WARNING | Đổi routing, đổi trạng thái API, mất khóa |
| `gateway.request`, `gateway.upstream.failed`, `gateway.redis.failed`, `gateway.startup`, `gateway.shutdown` | INFO / WARNING | Request qua gateway, API phía sau lỗi, Redis lỗi |
| `status.registry.unreachable` | WARNING | `status` không hỏi được MLflow |

## Gặp lỗi

| Luồng | Hiện tượng | Cách xử lý |
|---|---|---|
| chung | `curl localhost:5001/health` không trả lời | Server đang cài (lần đầu vài phút): `docker logs -f mlflow_server` |
| chung | `Config ...` / `Mục ... có khóa không hỗ trợ` / `eval.gate dùng metric ...` (mã thoát 2) | Sửa file YAML theo thông báo (mục 4) |
| chung | `... đã được khởi tạo với config khác` | Singleton giữ config cũ: `Lop.reset()` / `ConfigSingleton.reset_all()` rồi tạo lại |
| A | `Local skill uploads require an HTTP tracking server with --serve-artifacts` | `tracking_uri` phải là server HTTP có `--serve-artifacts` (xem `docker-compose.yml`) |
| A | Lỗi kết nối `localhost:9000` khi chấm | Thiếu / sai thông tin MinIO trong `.env` hoặc `mlflow.env` |
| A | `... không đúng cấu trúc skill: cần SKILL.md và thư mục scripts/` | Thư mục skill thiếu `SKILL.md` hoặc `scripts/` |
| A | `valid_json: false`, câu trả lời chứa `Từ chối: chỉ được chạy ...` | SKILL.md hướng dẫn chạy lệnh không phải `python /skills/<skill>/scripts/<file>.py` |
| A | `api.class=... phải là lớp kế thừa skillops.api.SkillAPI` | Lớp API phải `class X(SkillAPI)` |
| B | `promote` báo chưa có kết quả eval | Người phát triển chạy `skillops eval --version <n>` trước |
| B | API / `serve` báo lỗi khi bật | Chưa có version nào mang alias: `promote` trước |
| B | `deploy` báo `Chưa có version nào mang ...@prod` | `promote` trước, hoặc `deploy --version <n>` |
| B | `Đang có lần triển khai khác giữ khóa` | Chờ lần kia xong (`status` → `warnings`); khóa tự hết hạn sau thời gian dài nhất của một lần deploy |
| B | `API mới không sẵn sàng sau ...s` / `Tiến trình API mới đã thoát` | Xem `<deploy.log_dir>/<deploy_id>.log` (thường: thiếu biến trong `.env`, MLflow không tới được) |
| B | `Smoke test câu 1 không đạt: HTTP 422` | `request_model` khác mặc định: cài hook `smoke_request` ([A5](#a5-viết-api-cho-skill)) |
| B | Gateway trả `503` | Chưa deploy bản nào: `skillops deploy` |
| B | `Hết cổng trống trong deploy.api_port_range` | Nới `api_port_range` hoặc `skillops undeploy` dọn API cũ |
| B | Lỗi kết nối Redis | `docker compose up -d redis`, kiểm `REDIS_URL` |
| C | `ModuleNotFoundError: No module named 'skillops'` khi chạy lệnh trong `.venv/bin` | `.venv` được chép từ thư mục khác nên shebang trỏ sai: chạy `make venv` để tạo lại từ đầu |
| C | `make test` dừng ở flake8 / pylint | `make style` để tự sửa định dạng, phần còn lại sửa theo dòng được báo |

Tắt: `skillops undeploy` và dừng gateway; `docker compose stop` (giữ dữ liệu), `docker compose down -v` (xóa luôn
dữ liệu, không khôi phục được).
