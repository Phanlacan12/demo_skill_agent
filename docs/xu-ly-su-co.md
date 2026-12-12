# Xử lý sự cố

[← README](../README.md)

Lỗi xếp theo luồng. Mọi lệnh `skillops` báo lỗi bằng một dòng log rõ ràng (không in traceback thô) và mã thoát
`2`; `1` là "không đạt" (gate, deploy), không phải lỗi.

**Mục lục:** [Chung](#chung) · [MLflow](#mlflow) · [Phát triển skill](#phát-triển-skill) ·
[Ship lên prod](#ship-lên-prod) · [Phát triển thư viện](#phát-triển-thư-viện) · [Tắt và dọn dẹp](#tắt-và-dọn-dẹp)

## Chung

| Hiện tượng | Cách xử lý |
|---|---|
| `Config ...` / `Mục ... có khóa không hỗ trợ` / `eval.gate dùng metric ...` | Sửa `skillops.yaml` theo thông báo ([File config của skill](phat-trien-skill.md#9-file-config-của-skill-skillopsyaml)) |
| `Project có mục không hỗ trợ` / `project=...: cần tên project` / `rollout.strategy=...` | Sửa file project theo thông báo ([Project](ship-len-prod.md#2-project-file-config-và-gateway-riêng)) |
| `Config có mục không hỗ trợ: ['deploy']` (khi chạy lệnh với `skillops.yaml` cũ) | Bỏ mục `deploy:` khỏi `skillops.yaml`, chuyển sang file project |
| `... đã được khởi tạo với config khác` | Singleton giữ config cũ: `Lop.reset()` / `ConfigSingleton.reset_all()` rồi tạo lại ([Python API](phat-trien-skill.md#6-python-api)) |

## MLflow

| Hiện tượng | Cách xử lý |
|---|---|
| `curl localhost:5001/health` không trả lời | Server đang cài (lần đầu vài phút): `docker logs -f mlflow_server` |
| `Local skill uploads require an HTTP tracking server with --serve-artifacts` | `mlflow.tracking_uri` phải là server HTTP bật `--serve-artifacts` ([Server MLflow](mlflow.md#5-server-mlflow-gồm-những-gì)) |
| Lỗi kết nối `localhost:9000` khi chấm | Thiếu / sai thông tin MinIO (`MLFLOW_S3_ENDPOINT_URL`, khóa AWS) trong `.env` hoặc `mlflow.env` |
| Lệnh `mlflow skills ...` không tới được server | Nạp biến của `.env` trước: `set -a; source .env; set +a` |

## Phát triển skill

| Hiện tượng | Cách xử lý |
|---|---|
| `... không đúng cấu trúc skill: cần SKILL.md và thư mục scripts/` | Thư mục skill thiếu `SKILL.md` hoặc `scripts/` ([Một skill gồm những gì](phat-trien-skill.md#1-một-skill-gồm-những-gì)) |
| `valid_json: false`, câu trả lời chứa `Từ chối: chỉ được chạy ...` | SKILL.md hướng dẫn chạy lệnh không phải `python /skills/<skill>/scripts/<file>.py` |
| `api.class=... phải là lớp kế thừa skillops.api.SkillAPI` | Lớp API phải `class X(SkillAPI)` ([Viết API cho skill](phat-trien-skill.md#5-viết-api-cho-skill)) |
| `serve` báo lỗi khi bật | Chưa có version nào mang alias: `promote` trước |

## Ship lên prod

| Hiện tượng | Cách xử lý |
|---|---|
| `promote` báo chưa có kết quả eval | Người phát triển chạy `skillops eval --version <n>` trước |
| `deploy` báo `Chưa có version nào mang ...@prod` | `promote` trước, hoặc `deploy --version <n>` |
| `Đang có lần triển khai khác giữ khóa` | Chờ lần kia xong (`status` → `warnings`); khóa tự hết hạn sau thời gian dài nhất của một lần deploy |
| `API mới không sẵn sàng sau ...s` / `Tiến trình API mới đã thoát` | Xem `<log_dir của project>/<deploy_id>.log` (thường: thiếu biến trong `.env`, MLflow không tới được) |
| `Smoke test câu 1 không đạt: HTTP 422` | `request_model` khác mặc định: cài hook `smoke_request` ([Viết API cho skill](phat-trien-skill.md#5-viết-api-cho-skill)) |
| Gateway trả `503` | Chưa deploy bản nào: `skillops deploy` |
| `Hết cổng trống trong api_port_range` | Nới `api_port_range` của project hoặc `skillops --project ... undeploy` dọn API cũ |
| Gateway trả `404` cho `/<skill>/...` | Skill chưa được deploy vào project này (hoặc đã undeploy): `skillops --config ... --project ... deploy` |
| `skill.name=... không dùng được làm đường dẫn trên gateway` | Đổi `skill.name` sang chữ thường, số, `-`, `_` (khác `gateway`) |
| `deploy cần config của skill (--config)` | Lệnh `deploy` / `rollback` cần cả `--config` (skill) lẫn `--project` |
| Lỗi kết nối Redis | `docker compose up -d redis`, kiểm `REDIS_URL` |

## Phát triển thư viện

| Hiện tượng | Cách xử lý |
|---|---|
| `ModuleNotFoundError: No module named 'skillops'` khi chạy lệnh trong `.venv/bin` | `.venv` được chép từ thư mục khác nên shebang trỏ sai: `make venv` để tạo lại từ đầu |
| `make test` dừng ở flake8 / pylint | `make style` để tự sửa định dạng, phần còn lại sửa theo dòng được báo |

## Tắt và dọn dẹp

```bash
skillops undeploy           # tắt mọi API đã deploy, xóa routing; rồi dừng gateway
docker compose stop         # dừng MLflow, Postgres, MinIO, Redis, giữ dữ liệu
docker compose down -v      # xóa luôn dữ liệu (run, version trong kho), không khôi phục được
```
