# skillops: phát triển và ship skill của AI agent lên prod bằng MLflow

`skillops` là thư viện Python cho vòng đời của một skill của AI agent (deepagents):

- **eval, đăng ký, xét duyệt** skill trên [MLflow](docs/mlflow.md) Skill Registry;
- **deploy skill vào project**: đóng gói thành API và **chuyển traffic** sang bản mới không gián đoạn
  (blue-green, canary); mỗi project có **gateway riêng**, gọi skill theo `/<tên skill>/...`.

Ví dụ: [examples/phan-loai-van-ban](examples/phan-loai-van-ban), skill của agent văn thư phân loại văn bản đến,
chia theo hai vai: [phat-trien-skill/](examples/phan-loai-van-ban/phat-trien-skill) (người phát triển skill) và
[trien-khai/](examples/phan-loai-van-ban/trien-khai) (người deploy: hai project, đóng gói API khác nhau).
Ví dụ thứ hai: [examples/doi-soat-yeu-cau](examples/doi-soat-yeu-cau), skill đối soát URD ↔ SRS ↔ code, dùng
agent riêng kế thừa `skillops.BaseAgent` vì đọc cả tài liệu lẫn source code.
Ví dụ thứ ba: [examples/tham-dinh-urd](examples/tham-dinh-urd), skill thẩm định URD chạy thành một agent A2A: BE chỉ
thấy một agent sau gateway, các subagent chấm song song bên trong.
Ví dụ thứ tư: [examples/tham-dinh-sad-lld](examples/tham-dinh-sad-lld), skill doc-audit (SAD / LLD / Sizing, checklist C4
96 tiêu chí, pipeline LangGraph) chạy thành agent A2A sau gateway riêng; LLM của từng lệnh cắm vào pipeline qua state.

## Tài liệu

| Bạn là | Đọc |
|---|---|
| Mới bắt đầu, chưa biết MLflow | [MLflow là gì và skillops dùng nó thế nào](docs/mlflow.md) |
| Người viết skill (BA, dev) | [Luồng phát triển skill](docs/phat-trien-skill.md) |
| Người deploy / vận hành, CI | [Luồng ship lên prod](docs/ship-len-prod.md) |
| Cả hai (tra cứu) | [Lệnh skillops](docs/cli.md) · [Xử lý sự cố](docs/xu-ly-su-co.md) |
| Người sửa thư viện skillops | [Phát triển thư viện](docs/phat-trien-thu-vien.md) · [Chuẩn log](docs/chuan-log.md) |
| Tích hợp nền tảng Agent Review (A2A) | [Chuẩn hoá skillops theo hợp đồng A2A](docs/chuan-hoa-a2a.md) (đang thực hiện) |

## Hai vai trò, cô lập hẳn

Vòng đời của skill chia làm hai vai. Mỗi vai một loại file config, một thư mục làm việc, không vai nào cần file
của vai kia:

| | [Người phát triển skill](docs/phat-trien-skill.md) | [Người deploy](docs/ship-len-prod.md) |
|---|---|---|
| Ai | BA, dev viết skill | Vận hành, hoặc CI/CD |
| Làm gì | **Skill** (SKILL.md, scripts, assets) và **eval** (goldset, scorer, gate); eval tới khi đạt, promote lên `@prod` | **Config project** (gateway, Redis, cổng, rollout) và **đóng gói skill thành API cho từng project**; deploy, theo dõi, rollback |
| Config | `skillops.yaml`: MLflow, skill, agent, eval (không có API) | File **project** (mỗi project một file): MLflow, Redis, gateway, rollout, `skills.<tên>.api` |
| Code riêng | Scorer tự viết (`phan_loai_scorers.py`) | Lớp API (`classify_api.py`, kế thừa `SkillAPI`) |
| Cài | `pip install -e ".[api]"` (`api` chỉ để `serve` thử) | `pip install -e ".[api,deploy]"` |
| Cần chạy | MLflow | MLflow, Redis (nhiều project dùng chung được) |
| Lệnh (`--config`) | `eval`, `register`, `promote`, `all`, `serve` (thử) | (`--project`) `gateway`, `deploy`, `status`, `rollback`, `undeploy`, `serve` |
| Kết quả | Một **version** trong kho mang `@prod`, đã eval | API của skill sau gateway của project, phục vụ đúng version đó |
| Ảnh hưởng người dùng | Không: chưa có gì nhận traffic | Có, từ lúc gateway chuyển traffic sang bản mới |

Hai vai gặp nhau ở **tên skill + version trong Skill Registry**. Lúc `eval --version`, skillops ghi lên version
cả điểm lẫn **agent đã eval** (model, system prompt...), nên người deploy không cần `skillops.yaml`, goldset hay
scorer: prod chạy đúng điều kiện đã qua gate. Người deploy chỉ chọn **project** và **cách đóng gói API**:

```bash
skillops --project van-thu.yaml    deploy --skill phan-loai-van-ban   # van-thu :8000, API /v1/classify
skillops --project thu-nghiem.yaml deploy --skill phan-loai-van-ban   # thu-nghiem :8001, API gốc /v1/invoke
```

```mermaid
flowchart LR
    subgraph A["Người phát triển skill (--config skillops.yaml)"]
        A1["Sửa skill, goldset,<br/>scorer"] --> A2["eval --skill<br/>thư mục trên máy"]
        A2 -->|"chưa đạt"| A1
        A2 -->|"đạt"| A3["register<br/>→ version n (draft)"]
        A3 --> A4["eval --version n<br/>điểm + agent ghi lên version"]
        A4 --> A5{"promote n<br/>đạt gate?"}
        A5 -.->|"trượt"| A1
    end
    subgraph B["Người deploy (--project P)"]
        B0["file project P<br/>+ lớp API của P"] --> B3
        B3["deploy --skill tên<br/>dựng API ghim n, kiểm tra"] -->|"đạt"| B4["gateway của P chuyển traffic<br/>blue-green / canary"]
        B3 -.->|"không đạt"| B5["bản cũ vẫn phục vụ"]
        B4 -.->|"có vấn đề"| B6["rollback"]
        B4 --> B7["status"]
    end
    A5 -->|"đạt: @prod = n<br/>(bàn giao: tên skill + version)"| B3
```

## Khái niệm

Khái niệm của MLflow (experiment, run, skill version, alias, tag, digest) được giải thích trong
[MLflow là gì](docs/mlflow.md). Khái niệm riêng của skillops:

| Thuật ngữ | Nghĩa | Trong ví dụ |
|---|---|---|
| **Skill** | Thư mục theo chuẩn Agent Skills: `SKILL.md`, `scripts/`, `assets/`... | `skills/v3/phan-loai-van-ban` |
| **Goldset** | Tập câu mẫu có đáp án đúng, dùng để eval | `data/eval.jsonl` |
| **Scorer** | Cách eval một câu trả lời, sinh ra một metric | `exact_match` → `accuracy` |
| **Gate** | Ngưỡng điểm tối thiểu để được lên alias | `accuracy >= 0.70` |
| **Promote** | Xét duyệt: đạt gate (và không kém bản đang chạy) thì chuyển alias `@prod` sang version mới | `skillops promote --version 3` |
| **Project** | Nhóm skill phục vụ chung sau một gateway; mỗi project một file config, tên riêng trong Redis | `van-thu` (`:8000`), `thu-nghiem` (`:8001`) |
| **Đóng gói API** | Lớp API (kế thừa `SkillAPI`) mà project dùng để phục vụ một skill; khai báo ở `skills.<tên>.api` của project | `van-thu`: `ClassifyAPI` (`/v1/classify`); `thu-nghiem`: API gốc (`/v1/invoke`) |
| **Gateway** | Điểm vào cố định của một project, chuyển `/<tên skill>/...` tới deployment đang phục vụ skill đó | `:8000/phan-loai-van-ban/v1/classify` |
| **Deployment** | Một tiến trình API ghim đúng một version của skill trong project, có `deploy_id` | `v3-1a2b3c` trên cổng 8102 |
| **Stable / Canary** | Bản nhận phần lớn traffic / bản mới nhận thử `x%` traffic | stable v2, canary v3 10% |
| **Blue-green / Canary** | Chuyển 100% traffic một lần / chuyển dần theo từng bước, theo dõi lỗi | `rollout.strategy` của project |

Bản được eval, bản được duyệt và bản được phục vụ là **cùng một version trong kho**: MLflow kiểm digest mỗi lần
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
cp .env.example .env          # thông tin kết nối và secret; SKILL_MODEL=claude-cli:sonnet (cần `claude` đã đăng nhập)
bash examples/phan-loai-van-ban/run_demo.sh chuan-bi   # kiểm tra máy
bash examples/phan-loai-van-ban/run_demo.sh tat-ca     # chạy hết các màn theo thứ tự rồi dọn dẹp
```

Kịch bản demo đầy đủ (từng màn: lệnh, lời dẫn, màn hình MLflow UI cần mở, cách kiểm tra):
[examples/phan-loai-van-ban/KICH-BAN-DEMO.md](examples/phan-loai-van-ban/KICH-BAN-DEMO.md). `run_demo.sh` đóng cả
hai vai, mỗi vai chạy trong thư mục của mình (phần deploy không đọc gì trong `phat-trien-skill/`):

| Màn | Vai | Kết quả |
|---|---|---|
| a2 | phát triển | v1 **trượt gate** (accuracy 0.47, mã thoát 1) |
| a3 | phát triển | v2 **lên @prod** (0.76), bàn giao `phan-loai-van-ban@prod` |
| b1 | deploy | API ghim v2 sau gateway của `van-thu` (:8000) |
| a4, b2 | cả hai | v3 (0.82) lên `@prod`, deploy blue-green trong lúc có traffic: client không gặp lỗi |
| a5, a6 | phát triển | Phân tích lỗi trên MLflow UI; v4 chỉ sửa `SKILL.md` (1.0) lên `@prod` |
| b3 .. b6 | deploy | Canary v4, nghiệm thu, rollback, từ chối version chưa eval |

Chi tiết từng file của ví dụ: [examples/phan-loai-van-ban/README.md](examples/phan-loai-van-ban/README.md).

Muốn số version bắt đầu từ 1: làm sạch kho trước ([Kịch bản, mục 1.3](examples/phan-loai-van-ban/KICH-BAN-DEMO.md#13-làm-sạch-kho-trước-buổi-demo)).
Xem kết quả trên http://localhost:5001 (cách đọc giao diện:
[MLflow là gì, mục 7](docs/mlflow.md#7-xem-trên-giao-diện-web)). Tắt và dọn dẹp:
[Xử lý sự cố](docs/xu-ly-su-co.md#tắt-và-dọn-dẹp).
