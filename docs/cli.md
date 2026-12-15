# Lệnh skillops

[← README](../README.md)

Tham chiếu lệnh của cả hai vai. Mỗi vai một file config, **mỗi lệnh chỉ đọc đúng một loại**:

| Vai | Config | Chọn bằng | Tham chiếu |
|---|---|---|---|
| Người phát triển skill | `skillops.yaml` của skill | `--config` hoặc `SKILLOPS_CONFIG` (mặc định `./skillops.yaml`) | [File config của skill](phat-trien-skill.md#9-file-config-của-skill-skillopsyaml) |
| Người deploy | file của project (vd `van-thu.yaml`) | `--project` hoặc `SKILLOPS_PROJECT` (mặc định `./project.yaml`) | [Project: file config và gateway riêng](ship-len-prod.md#2-project-file-config-và-gateway-riêng) |

**Mục lục:** [1. Cú pháp](#1-cú-pháp) · [2. Lệnh](#2-lệnh) · [3. stdout và mã thoát](#3-stdout-và-mã-thoát) · [4. File .env](#4-file-env)

---

## 1. Cú pháp

```bash
skillops [--config skillops.yaml] [--project project.yaml] <lệnh> [tham số]   # hoặc: python -m skillops ...
```

`--config` và `--project` đặt **trước** tên lệnh. `--skill` có hai nghĩa theo vai: với lệnh của người phát
triển là **thư mục skill** (tương đối theo thư mục hiện tại); với lệnh của người deploy là **tên skill** trong
Skill Registry. Đường dẫn bên trong file YAML tính theo thư mục chứa file đó.

## 2. Lệnh

| Vai | Lệnh | Cần | Làm gì | stdout |
|---|---|---|---|---|
| phát triển | `eval --skill <thư mục>` | `--config` | Eval thư mục skill trên máy (chưa đăng ký), ghi run | `run_id` |
| phát triển | `register --skill <thư mục>` | `--config` | Đăng ký thành version mới (draft, `stage=candidate`) | số version |
| phát triển | `eval --version <n>` | `--config` | Tải version `<n>` về, eval, ghi điểm + `eval_run_id` + agent đã eval lên tag của version | `run_id` |
| phát triển | `promote --version <n>` | `--config` | Đạt gate thì lên alias ([Promote](phat-trien-skill.md#promote)) | |
| phát triển | `all --skill <thư mục>` | `--config` | `register` + `eval --version` + `promote` | |
| phát triển | `serve [--host] [--port]` | `--config` | Thử nhanh qua API gốc (`/v1/invoke`), agent trong `skillops.yaml`, đi theo alias ([Thử skill qua API](phat-trien-skill.md#5-thử-skill-qua-api)) | |
| deploy | `gateway [--host] [--port]` | `--project` | Bật gateway riêng của project ([Gateway của project](ship-len-prod.md#4-gateway-của-project)) | |
| deploy | `deploy --skill <tên> [--version <n>] [--strategy bluegreen\|canary]` | `--project` | Deploy skill vào project: dựng API (lớp của project) ghim version, kiểm tra, chuyển traffic, tắt bản cũ ([Deploy skill vào project](ship-len-prod.md#5-deploy-skill-vào-project-blue-green-canary)) | JSON |
| deploy | `rollback --skill <tên> [--strategy ...]` | `--project` | Dựng lại version phục vụ trước đó của skill trong project ([Rollback](ship-len-prod.md#6-rollback)) | JSON |
| deploy | `status [--skill <tên>]` | `--project` | Trạng thái project / một skill ([Theo dõi: status](ship-len-prod.md#7-theo-dõi-status)) | JSON |
| deploy | `undeploy [--skill <tên>]` | `--project` | Tắt API, gỡ skill (bỏ trống: mọi skill) khỏi project ([undeploy](ship-len-prod.md#8-gỡ-skill-khỏi-project-undeploy)) | JSON |
| deploy | `serve --skill <tên> [--host] [--port]` | `--project` | API một tiến trình với lớp API của project, đi theo alias ([Chế độ một tiến trình](ship-len-prod.md#9-chế-độ-một-tiến-trình)) | |

## 3. stdout và mã thoát

Log ra **stderr**, stdout chỉ in kết quả để script/CI lấy được:

```bash
V=$(skillops register --skill skills/v4/phan-loai-van-ban)
skillops eval --version "$V" > /dev/null
skillops promote --version "$V" || echo "version $V không lên prod"
skillops --project van-thu.yaml deploy --skill phan-loai-van-ban | python -c 'import json,sys; print(json.load(sys.stdin)["deploy_id"])'
```

| Mã thoát | Nghĩa |
|---|---|
| `0` | Thành công |
| `1` | Không lên alias; bản mới không đạt khi deploy (bản cũ vẫn phục vụ); đang có lần triển khai khác; chưa có version để deploy / rollback |
| `2` | Lỗi: config sai hoặc thiếu, lỗi kết nối...; chi tiết trong log, không in traceback thô |

## 4. File .env

`.env` chỉ giữ thông tin kết nối và secret, xem `.env.example`. skillops nạp `.env` cạnh file YAML, không có thì
tìm từ thư mục hiện tại đi lên; biến đã đặt sẵn trong shell không bị ghi đè.

| Biến | Vai | Dùng trong |
|---|---|---|
| `MLFLOW_TRACKING_URI`, `MLFLOW_S3_ENDPOINT_URL`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | cả hai | Kết nối MLflow và kho file (`mlflow:` trong `skillops.yaml` và trong file project) |
| `SKILL_MODEL` | phát triển | `agent.model` khi eval (được ghi vào tag `agent` của version) |
| API key của model (vd `ANTHROPIC_API_KEY`) | cả hai | Eval (phát triển); máy chạy API khi deploy (agent đã eval dùng model đó) |
| `REDIS_URL` | deploy | `redis_url` của file project (nhiều project dùng chung được) |
| `ROLLOUT_STRATEGY`, `CANARY_STEP_INTERVAL_S` | deploy | `rollout:` của project ví dụ |
| `LOG_LEVEL`, `LOG_FORMAT` | cả hai | Mục `log:` ([Chuẩn log](chuan-log.md)) |
