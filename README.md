# skillops: phát triển và ship skill của AI agent lên prod bằng MLflow

`skillops` là thư viện Python cho vòng đời của một skill của AI agent (deepagents):

- **chấm điểm, đăng ký, xét duyệt** skill trên [MLflow](docs/mlflow.md) Skill Registry;
- **deploy skill vào project**: đóng gói thành API và **chuyển traffic** sang bản mới không gián đoạn
  (blue-green, canary); mỗi project có **gateway riêng**, gọi skill theo `/<tên skill>/...`.

Ví dụ: [examples/phan-loai-van-ban](examples/phan-loai-van-ban) (skill của agent văn thư phân loại văn bản đến,
luồng phát triển) và [examples/projects](examples/projects) (hai project để deploy skill vào, luồng ship).

## Tài liệu

| Bạn là | Đọc |
|---|---|
| Mới bắt đầu, chưa biết MLflow | [MLflow là gì và skillops dùng nó thế nào](docs/mlflow.md) |
| Người viết skill (BA, dev) | [Luồng phát triển skill](docs/phat-trien-skill.md) |
| Người deploy / vận hành, CI | [Luồng ship lên prod](docs/ship-len-prod.md) |
| Cả hai (tra cứu) | [Lệnh skillops](docs/cli.md) · [Xử lý sự cố](docs/xu-ly-su-co.md) |
| Người sửa thư viện skillops | [Phát triển thư viện](docs/phat-trien-thu-vien.md) · [Chuẩn log](docs/chuan-log.md) |

## Hai luồng làm việc

Vòng đời của skill chia làm hai luồng, thường do hai vai khác nhau phụ trách:

| | [Phát triển skill](docs/phat-trien-skill.md) | [Ship lên prod](docs/ship-len-prod.md) |
|---|---|---|
| Ai làm | Người viết skill (BA, dev) | Người deploy / vận hành, hoặc CI |
| Làm gì | Sửa skill, goldset, cách chấm, API; chấm tới khi đạt | Xét duyệt version, gắn `@prod`, chọn project để deploy, theo dõi, rollback |
| Config | `skillops.yaml` của skill: MLflow, agent, goldset, scorer, gate, lớp API | File của **project** (mỗi project một file): Redis, gateway, cổng API, cách rollout |
| Cài | `pip install -e ".[api]"` | `pip install -e ".[api,deploy]"` |
| Cần chạy | MLflow | MLflow, Redis (nhiều project dùng chung được) |
| Lệnh | `eval --skill`, `register`, `eval --version`, `serve` (thử) | `promote`, `gateway`, `deploy`, `status`, `rollback`, `undeploy` |
| Kết quả | Một **version** trong kho, đã có điểm | API của skill sau gateway của project, phục vụ đúng version đó |
| Ảnh hưởng người dùng | Không: version mới chỉ là `draft` | Có, từ lúc gateway của project chuyển traffic sang bản mới |

Hai luồng gặp nhau ở **một con số: version `n` trong Skill Registry**, đã chấm, điểm nằm trên tag của version.
Người phát triển bàn giao `n` (cùng `skillops.yaml`); người deploy quyết định **deploy skill vào project nào**:

```bash
skillops --config skillops.yaml --project projects/van-thu.yaml deploy       # project van-thu, gateway :8000
skillops --config skillops.yaml --project projects/thu-nghiem.yaml deploy    # project thu-nghiem, gateway :8001
```

```mermaid
flowchart LR
    subgraph A["Phát triển skill (draft, người dùng không bị ảnh hưởng)"]
        A1["Sửa skill, goldset,<br/>scorer, API"] --> A2["eval --skill<br/>chấm thư mục trên máy"]
        A2 -->|"chưa đạt"| A1
        A2 -->|"đạt"| A3["register<br/>→ version n (draft)"]
        A3 --> A4["eval --version n<br/>điểm chính thức"]
    end
    subgraph B["Ship lên prod"]
        B1{"promote n<br/>đạt gate?"} -->|"đạt"| B2["@prod = n"]
        B2 --> B3["deploy vào project P<br/>dựng API ghim n, kiểm tra"]
        B3 -->|"đạt"| B4["gateway của P chuyển traffic<br/>blue-green / canary"]
        B3 -.->|"không đạt"| B5["bản cũ vẫn phục vụ"]
        B4 -.->|"có vấn đề"| B6["rollback"]
        B4 --> B7["status"]
    end
    A4 -->|"bàn giao version n"| B1
    B1 -.->|"trượt: sửa tiếp"| A1
```

## Khái niệm

Khái niệm của MLflow (experiment, run, skill version, alias, tag, digest) được giải thích trong
[MLflow là gì](docs/mlflow.md). Khái niệm riêng của skillops:

| Thuật ngữ | Nghĩa | Trong ví dụ |
|---|---|---|
| **Skill** | Thư mục theo chuẩn Agent Skills: `SKILL.md`, `scripts/`, `assets/`... | `skills/v3/phan-loai-van-ban` |
| **Goldset** | Tập câu mẫu có đáp án đúng, dùng để chấm | `data/eval.jsonl` |
| **Scorer** | Cách chấm một câu trả lời, sinh ra một metric | `exact_match` → `accuracy` |
| **Gate** | Ngưỡng điểm tối thiểu để được lên alias | `accuracy >= 0.85` |
| **Promote** | Xét duyệt: đạt gate (và không kém bản đang chạy) thì chuyển alias `@prod` sang version mới | `skillops promote --version 3` |
| **Project** | Nhóm skill phục vụ chung sau một gateway; mỗi project một file config, tên riêng trong Redis | `van-thu` (`:8000`), `thu-nghiem` (`:8001`) |
| **Gateway** | Điểm vào cố định của một project, chuyển `/<tên skill>/...` tới deployment đang phục vụ skill đó | `:8000/phan-loai-van-ban/v1/classify` |
| **Deployment** | Một tiến trình API ghim đúng một version của skill trong project, có `deploy_id` | `v3-1a2b3c` trên cổng 8102 |
| **Stable / Canary** | Bản nhận phần lớn traffic / bản mới nhận thử `x%` traffic | stable v2, canary v3 10% |
| **Blue-green / Canary** | Chuyển 100% traffic một lần / chuyển dần theo từng bước, theo dõi lỗi | `rollout.strategy` của project |

Bản được chấm, bản được duyệt và bản được phục vụ là **cùng một version trong kho**: MLflow kiểm digest mỗi lần
tải skill, `deploy` kiểm lại version + digest của API mới trước khi cho nhận traffic.

## Cài đặt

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

## Chạy thử ví dụ

```bash
docker compose up -d          # MLflow 3.18.1 (http://localhost:5001) + Postgres + MinIO + Redis
curl localhost:5001/health    # in OK là xong (lần đầu mất vài phút)
cp .env.example .env          # thông tin kết nối và secret; thường không cần sửa
bash examples/phan-loai-van-ban/run_demo.sh
```

`run_demo.sh` đi qua cả hai luồng:

| Bước | Luồng | Lệnh | Kết quả |
|---|---|---|---|
| 1 | phát triển → ship | `skillops all --skill skills/v1/...` | v1 **trượt gate** (accuracy 0.54, mã thoát 1) |
| 2 | phát triển → ship | `skillops all --skill skills/v2/...` | v2 **lên @prod** (0.92) |
| 3 | ship | `skillops --project van-thu.yaml gateway &`, `... deploy` | API ghim v2 sau gateway của `van-thu` (:8000) |
| 4 | phát triển → ship | `skillops eval --skill skills/v3/...`, `skillops all ...` | v3 (1.0) thay v2 trên `@prod` |
| 5 | ship | `skillops --project van-thu.yaml deploy` trong lúc có traffic | API v3 nhận traffic, API v2 tắt; client không gặp lỗi |
| 6 | ship | `skillops --project van-thu.yaml status` | Trạng thái project (JSON) |

```bash
ROLLOUT_STRATEGY=canary CANARY_STEP_INTERVAL_S=5 bash examples/phan-loai-van-ban/run_demo.sh   # chạy canary
DEMO_SECOND_PROJECT=1 bash examples/phan-loai-van-ban/run_demo.sh   # deploy thêm vào thu-nghiem (:8001)
```

Chi tiết từng file của ví dụ: [examples/phan-loai-van-ban/README.md](examples/phan-loai-van-ban/README.md).

Chạy lại script sẽ được version 4, 5...; từ lần hai, v2 bị giữ lại (`promote.kept_current`) vì `@prod` đang là
bản tốt hơn. Đó là đúng thiết kế. Xem kết quả trên http://localhost:5001 (cách đọc giao diện:
[MLflow là gì, mục 7](docs/mlflow.md#7-xem-trên-giao-diện-web)). Tắt và dọn dẹp:
[Xử lý sự cố](docs/xu-ly-su-co.md#tắt-và-dọn-dẹp).
