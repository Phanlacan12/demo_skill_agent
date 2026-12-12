# MLflow là gì và skillops dùng nó thế nào

[← README](../README.md)

Tài liệu cho người **chưa quen MLflow**. Đọc xong sẽ biết: MLflow là gì, các khái niệm (experiment, run, skill
version, alias...), server MLflow gồm những gì, mỗi lệnh `skillops` ghi gì lên MLflow và xem kết quả ở đâu.

**Mục lục:** [1. MLflow là gì](#1-mlflow-là-gì) · [2. Các thành phần](#2-các-thành-phần-của-mlflow) ·
[3. Tracking](#3-tracking-sổ-ghi-các-lần-eval) · [4. Skill Registry](#4-skill-registry-kho-skill-có-phiên-bản) ·
[5. Server MLflow](#5-server-mlflow-gồm-những-gì) · [6. skillops dùng MLflow thế nào](#6-skillops-dùng-mlflow-thế-nào) ·
[7. Xem trên giao diện web](#7-xem-trên-giao-diện-web) · [8. Truy vấn bằng Python và CLI](#8-truy-vấn-bằng-python-và-cli) ·
[9. Lưu ý](#9-lưu-ý)

---

## 1. MLflow là gì

**MLflow** là nền tảng mã nguồn mở (do Databricks khởi xướng) để quản lý vòng đời của mô hình học máy và ứng
dụng AI: ghi lại từng lần thử nghiệm, lưu sản phẩm (model, prompt, skill) thành các **phiên bản**, đánh giá chất
lượng và chọn bản nào được đưa lên môi trường thật. MLflow gồm hai phần:

- **thư viện Python** `mlflow`: code gọi để ghi kết quả, đăng ký, tải phiên bản;
- **tracking server**: nơi lưu tập trung, có **giao diện web** để xem và so sánh.

Vì sao skillops cần MLflow? Một skill được sửa và eval rất nhiều lần. Không có chỗ ghi chép chung thì không
trả lời được những câu như:

| Câu hỏi | MLflow trả lời bằng |
|---|---|
| Bản skill nào đạt bao nhiêu điểm, eval trên dữ liệu nào, bằng cách eval nào? | **Run** trong Tracking |
| Bản đang chạy cho người dùng là bản nào? Trước đó là bản nào? | **Alias** `@prod` và **status** trong Skill Registry |
| Bản được eval có đúng là bản đang chạy không? | **Digest** của skill version |
| Muốn quay lại bản cũ thì lấy ở đâu? | Mọi version vẫn nằm trong kho, tải lại được |

skillops không tự làm kho hay sổ ghi chép mà dùng MLflow cho cả hai việc này.

## 2. Các thành phần của MLflow

| Thành phần | Dùng để | skillops có dùng |
|---|---|---|
| **Tracking** | Ghi mỗi lần chạy (run): tham số, điểm, file kết quả | Có: mỗi lần eval là một run |
| **Skill Registry** | Kho skill của agent, đánh số phiên bản, gắn alias | Có: nơi lưu và chọn bản phục vụ |
| **GenAI scorers** (`mlflow.genai.scorers`) | Hàm eval, kể cả LLM làm giám khảo (`Correctness`, `Guidelines`...) | Tùy chọn: scorer `type: mlflow` |
| **Datasets** | Ghi dữ liệu đã dùng cho một run | Có: goldset gắn vào run eval |
| Model Registry | Kho model (file trọng số, pipeline ML) | Không: skill không phải model |
| Prompt Registry | Kho prompt có phiên bản | Không |
| Tracing | Ghi từng bước của một lần gọi LLM / agent | Không (lời gọi API của người dùng chưa được ghi lên MLflow) |

## 3. Tracking: sổ ghi các lần eval

```mermaid
flowchart LR
    E["Experiment<br/>skill-phan-loai-van-ban"] --> R1["Run: eval v1<br/>accuracy 0.54"]
    E --> R2["Run: eval v2<br/>accuracy 0.92"]
    E --> R3["Run: eval v3<br/>accuracy 1.0"]
    R3 --> P["Params<br/>skill_uri, model, gate..."]
    R3 --> M["Metrics<br/>accuracy, valid_json_rate..."]
    R3 --> A["Artifacts<br/>eval/results.json, logs/eval.log..."]
    R3 --> D["Datasets<br/>goldset"]
```

| Khái niệm | Nghĩa | Trong skillops |
|---|---|---|
| **Experiment** | "Cuốn sổ" gom các run cùng chủ đề | `mlflow.experiment` trong YAML, ví dụ `skill-phan-loai-van-ban` |
| **Run** | Một lần chạy, có `run_id` riêng | Mỗi lần `skillops eval` (hoặc `all`) |
| **Param** | Giá trị đầu vào, ghi một lần, dạng chuỗi | Skill nào, goldset nào, model nào, gate nào |
| **Metric** | Con số đo được | Điểm của từng scorer, `latency_p50_ms` |
| **Tag** | Nhãn `khóa = giá trị` gắn thêm | `eval_target = local` hoặc `registry` |
| **Artifact** | File bất kỳ đi kèm run | Bảng kết quả từng mẫu, công thức eval, log, mô tả API |
| **Dataset** | Dữ liệu run đã dùng, có digest | Goldset |

Danh sách đầy đủ những gì skillops ghi vào một run: [Phát triển skill, mục 4](phat-trien-skill.md#4-những-gì-được-ghi-lên-mlflow).

## 4. Skill Registry: kho skill có phiên bản

Skill Registry có từ **MLflow 3.18**. Mỗi lần đăng ký, cả thư mục skill (`SKILL.md`, `scripts/`, `assets/`...)
được tải lên kho thành một **version** mới, đánh số tự động 1, 2, 3... Nội dung một version không đổi được nữa.

```mermaid
flowchart LR
    S["Skill: phan-loai-van-ban"] --> V1["version 1<br/>status deprecated"]
    S --> V2["version 2<br/>status deprecated"]
    S --> V3["version 3<br/>status active"]
    S --> V4["version 4<br/>status draft"]
    PROD(["alias @prod"]) -.->|"trỏ tới"| V3
```

| Khái niệm | Nghĩa | Trong skillops |
|---|---|---|
| **Skill** | Một mục trong kho, định danh bằng tên | `skill.name` trong YAML |
| **Version** | Một bản đã đăng ký của skill | `skillops register` trả về số version |
| **URI** | Địa chỉ trỏ tới một version | `skills:/phan-loai-van-ban/3`, hoặc qua alias `skills:/phan-loai-van-ban@prod` |
| **Alias** | Tên gắn vào **đúng một** version, chuyển sang version khác được | `@prod` = bản được phép phục vụ người dùng |
| **Status** | Trạng thái của version | `draft` (mới đăng ký, chưa duyệt), `active` (đang mang alias), `deprecated` (bị thay) |
| **Tag** | Nhãn `khóa = giá trị` trên version | Điểm đã eval (`accuracy = 1.0`), `eval_run_id`, `stage` |
| **Digest** | "Dấu vân tay" của cả thư mục skill | MLflow kiểm digest mỗi lần tải về; hai version cùng digest thì nội dung giống hệt |

Alias là chỗ tách "đã có trong kho" khỏi "được phục vụ": đăng ký bản mới không ảnh hưởng ai, chỉ khi alias
`@prod` chuyển sang bản đó (lệnh `skillops promote`) thì bản đó mới được phép phục vụ.

## 5. Server MLflow gồm những gì

```mermaid
flowchart LR
    subgraph CL["Phía client"]
        SK["skillops<br/>(thư viện mlflow)"]
        BR["Trình duyệt"]
        CLI["Lệnh mlflow"]
    end
    subgraph SRV["docker-compose.yml"]
        MS["mlflow_server<br/>localhost:5001"]
        PG[("Postgres<br/>backend store:<br/>experiment, run, param,<br/>metric, version, alias")]
        S3[("MinIO (S3)<br/>artifact store:<br/>file của run, thư mục skill")]
    end
    SK -->|"HTTP"| MS
    BR -->|"giao diện web"| MS
    CLI -->|"HTTP"| MS
    MS --> PG
    MS -->|"--serve-artifacts"| S3
    SK -.->|"ghi artifact của run"| S3
```

| Phần | Lưu gì | Trong ví dụ |
|---|---|---|
| **Tracking server** | Nhận yêu cầu từ client, có giao diện web | `mlflow_server`, http://localhost:5001 (cổng 5000 trên macOS bị AirPlay chiếm) |
| **Backend store** | Dữ liệu dạng bảng: experiment, run, param, metric, tag, skill version, alias | Postgres `mlflow_postgres`, cổng 5432 |
| **Artifact store** | File: artifact của run, nội dung thư mục skill | MinIO `mlflow_minio`, bucket `mlflow`, console http://localhost:9001 |

Hai điểm cấu hình quan trọng:

- **`--serve-artifacts`**: server chuyển file giúp client tới artifact store. Đăng ký skill **bắt buộc** cần chế
  độ này, nên `mlflow.tracking_uri` phải là server HTTP; không dùng thẳng `sqlite:///` hay thư mục local được.
- Với cấu hình hiện tại (`--default-artifact-root s3://mlflow`), artifact của run được client ghi **thẳng** lên
  MinIO, nên máy chạy `skillops` cần `MLFLOW_S3_ENDPOINT_URL`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`
  trong `.env` (xem `.env.example`).

Server được dựng bằng `docker compose up -d` (lần đầu mất vài phút để cài mlflow); `curl localhost:5001/health`
in `OK` là sẵn sàng.

## 6. skillops dùng MLflow thế nào

| Lệnh skillops | Thao tác trên MLflow |
|---|---|
| `eval --skill <thư mục>` | Tạo **run** (tag `eval_target=local`), ghi param / metric / artifact, kèm bản sao thư mục skill |
| `register --skill <thư mục>` | `mlflow.genai.register_skill`: tạo **version** mới, status `draft`, tag `stage=candidate` |
| `eval --version <n>` | **Tải** version `n` về (kiểm digest), eval, tạo run (`eval_target=registry`), ghi điểm, `eval_run_id` và **agent đã eval** (tag `agent`) lên **tag của version** |
| `promote --version <n>` | Đọc tag điểm, so với gate; đạt thì **chuyển alias** `@prod` sang `n`, đổi **status** (`active` / `deprecated`) |
| `serve`, `deploy` | Tìm version theo **alias** (hoặc số version), tải về, kiểm digest; `deploy` đọc tag `agent` để phục vụ bằng đúng agent đã eval, lấy vài câu goldset trong run eval để smoke test |
| `status` | Đọc version đang mang alias để so với bản đang phục vụ |

```mermaid
sequenceDiagram
    participant Dev as Người phát triển
    participant Ops as Người deploy
    participant M as MLflow
    Dev->>M: eval --skill (run, eval_target=local)
    Dev->>M: register → version n (draft)
    Dev->>M: eval --version n → run + tag điểm, agent trên version n
    Dev->>M: promote n: đọc tag, đạt gate → @prod = n
    Ops->>M: deploy --skill tên: tải version @prod, kiểm digest, đọc tag agent
```

Thao tác với kho của người phát triển nằm trong `skillops/registry.py` (`SkillRegistry`); phía deploy dùng
`skillops/deploy/registry.py` (`ProjectRegistry`, chỉ cần file project).

## 7. Xem trên giao diện web

Mở http://localhost:5001:

| Muốn xem | Vào |
|---|---|
| Các lần eval của một skill | **Experiments** → `skill-phan-loai-van-ban` |
| Điểm, tham số của một lần eval | Bấm vào run → tab **Overview** (params, metrics, tags) |
| Kết quả từng mẫu, log, công thức eval | Trong run → tab **Artifacts**: `eval/results.json`, `logs/eval.log`, `eval/recipe.json` |
| So sánh nhiều lần eval | Tick nhiều run → **Compare** |
| Các version của skill, alias đang trỏ đâu | **Skill Registry** → `phan-loai-van-ban` |
| File thật trong kho | MinIO console http://localhost:9001 (`minioadmin` / `minioadmin`), bucket `mlflow` |

## 8. Truy vấn bằng Python và CLI

Cần các biến kết nối của `.env` trong môi trường: `set -a; source .env; set +a`.

```python
import mlflow

runs = mlflow.search_runs(
    experiment_names=["skill-phan-loai-van-ban"], order_by=["metrics.accuracy DESC"]
)
print(runs[["params.skill_uri", "metrics.accuracy", "metrics.valid_json_rate"]])
recipe = mlflow.artifacts.load_dict(f"runs:/{runs.run_id[0]}/eval/recipe.json")
```

```bash
mlflow skills search-versions skills:/phan-loai-van-ban                 # các version
mlflow skills get-version skills:/phan-loai-van-ban@prod --output json   # version đang mang @prod
mlflow skills set-alias skills:/phan-loai-van-ban --alias prod --version 7   # chuyển alias tay (không qua gate)
```

Chuyển alias bằng tay bỏ qua bước xét duyệt của skillops; chỉ dùng khi rollback có chủ đích
([Ship lên prod, mục 6](ship-len-prod.md#6-rollback)).

## 9. Lưu ý

- Skill Registry **còn ở giai đoạn thử nghiệm**; skillops ghim `mlflow==3.18.1` (cả thư viện lẫn server). Nâng
  phiên bản thì nâng cả hai và chạy `mlflow db upgrade` cho Postgres (`docker-compose.yml` đã tự chạy lệnh này).
- Dữ liệu MLflow nằm trong volume Docker của Postgres và MinIO: `docker compose stop` giữ dữ liệu,
  `docker compose down -v` **xóa hẳn**, không khôi phục được.
- Ai đăng ký được skill vào kho thì coi như có quyền đưa code lên máy chủ (script của skill chạy trên máy phục vụ
  API): giới hạn quyền truy cập MLflow server ở môi trường thật.
- Tài liệu gốc của MLflow: https://mlflow.org/docs/latest/
