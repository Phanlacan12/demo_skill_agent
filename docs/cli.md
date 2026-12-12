# Lệnh skillops

[← README](../README.md)

Tham chiếu lệnh của cả hai luồng. Mỗi luồng có file config riêng:

| Luồng | Config | Chọn bằng | Tham chiếu |
|---|---|---|---|
| Phát triển skill | `skillops.yaml` của skill | `--config` hoặc `SKILLOPS_CONFIG` (mặc định `./skillops.yaml`) | [File config của skill](phat-trien-skill.md#9-file-config-của-skill-skillopsyaml) |
| Ship lên prod | file của project (vd `projects/van-thu.yaml`) | `--project` hoặc `SKILLOPS_PROJECT` (mặc định `./project.yaml`) | [Project: file config và gateway riêng](ship-len-prod.md#2-project-file-config-và-gateway-riêng) |

**Mục lục:** [1. Cú pháp](#1-cú-pháp) · [2. Lệnh](#2-lệnh) · [3. stdout và mã thoát](#3-stdout-và-mã-thoát) · [4. File .env](#4-file-env)

---

## 1. Cú pháp

```bash
skillops [--config skillops.yaml] [--project project.yaml] <lệnh> [tham số]   # hoặc: python -m skillops ...
```

`--config` và `--project` đặt **trước** tên lệnh. Đường dẫn `--skill` tương đối tính theo thư mục hiện tại;
đường dẫn bên trong file YAML tính theo thư mục chứa file đó.

## 2. Lệnh

| Luồng | Lệnh | Cần | Làm gì | stdout |
|---|---|---|---|---|
| phát triển | `eval --skill <thư mục>` | `--config` | Chấm thư mục skill trên máy (chưa đăng ký), ghi run | `run_id` |
| phát triển | `register --skill <thư mục>` | `--config` | Đăng ký thành version mới (draft, `stage=candidate`) | số version |
| phát triển | `eval --version <n>` | `--config` | Tải version `<n>` về, chấm, ghi điểm lên tag của version | `run_id` |
| phát triển | `serve [--host] [--port]` | `--config` | Bật API một tiến trình, đi theo alias ([Chế độ một tiến trình](ship-len-prod.md#9-chế-độ-một-tiến-trình)) | |
| ship | `promote --version <n>` | `--config` | Xét duyệt `<n>` lên alias ([Xét duyệt: promote](ship-len-prod.md#3-xét-duyệt-promote)) | |
| cả hai | `all --skill <thư mục>` | `--config` | `register` + `eval --version` + `promote` | |
| ship | `gateway [--host] [--port]` | `--project` | Bật gateway riêng của project ([Gateway của project](ship-len-prod.md#4-gateway-của-project)) | |
| ship | `deploy [--version <n>] [--strategy bluegreen\|canary]` | `--config` + `--project` | Deploy skill vào project: dựng API mới, kiểm tra, chuyển traffic, tắt bản cũ ([Deploy skill vào project](ship-len-prod.md#5-deploy-skill-vào-project-blue-green-canary)) | JSON |
| ship | `rollback [--strategy ...]` | `--config` + `--project` | Dựng lại version phục vụ trước đó của skill trong project ([Rollback](ship-len-prod.md#6-rollback)) | JSON |
| ship | `status` | `--project` (+ `--config`: một skill) | Trạng thái project / skill ([Theo dõi: status](ship-len-prod.md#7-theo-dõi-status)) | JSON |
| ship | `undeploy` | `--project` (+ `--config`: một skill) | Tắt API, gỡ skill khỏi project ([undeploy](ship-len-prod.md#8-gỡ-skill-khỏi-project-undeploy)) | JSON |

## 3. stdout và mã thoát

Log ra **stderr**, stdout chỉ in kết quả để script/CI lấy được:

```bash
V=$(skillops register --skill skills/v4/phan-loai-van-ban)
skillops eval --version "$V" > /dev/null
skillops promote --version "$V" || echo "version $V không lên prod"
skillops --project ../projects/van-thu.yaml deploy | python -c 'import json,sys; print(json.load(sys.stdin)["deploy_id"])'
```

| Mã thoát | Nghĩa |
|---|---|
| `0` | Thành công |
| `1` | Không lên alias; bản mới không đạt khi deploy (bản cũ vẫn phục vụ); đang có lần triển khai khác; chưa có version để deploy / rollback |
| `2` | Lỗi: config sai hoặc thiếu, lỗi kết nối...; chi tiết trong log, không in traceback thô |

## 4. File .env

`.env` chỉ giữ thông tin kết nối và secret, xem `.env.example`. skillops nạp `.env` cạnh file YAML, không có thì
tìm từ thư mục hiện tại đi lên; biến đã đặt sẵn trong shell không bị ghi đè.

| Biến | Luồng | Dùng trong |
|---|---|---|
| `MLFLOW_TRACKING_URI`, `MLFLOW_S3_ENDPOINT_URL`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | cả hai | Kết nối MLflow và kho file (`mlflow:` trong `skillops.yaml`) |
| `SKILL_MODEL`, API key của model | cả hai | `agent.model`; máy chạy API khi deploy cũng cần |
| `REDIS_URL` | ship | `redis_url` của file project (nhiều project dùng chung được) |
| `ROLLOUT_STRATEGY`, `CANARY_STEP_INTERVAL_S` | ship | `rollout:` của project ví dụ |
| `LOG_LEVEL`, `LOG_FORMAT` | cả hai | Mục `log:` ([Chuẩn log](chuan-log.md)) |
