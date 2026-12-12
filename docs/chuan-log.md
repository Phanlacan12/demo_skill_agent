# Chuẩn log

[← README](../README.md)

Dành cho người sửa thư viện (quy ước khi viết log) và người vận hành (đọc log, tìm sự kiện). Cài đặt trong `skillops/utils/log.py`.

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
| `status.config.unreadable` | WARNING | `status` cả project không đọc được `skillops.yaml` đã đăng ký của một skill |
| `gateway.request`, `gateway.upstream.failed`, `gateway.redis.failed`, `gateway.startup`, `gateway.shutdown` | INFO / WARNING | Request qua gateway, API phía sau lỗi, Redis lỗi |
| `status.registry.unreachable` | WARNING | `status` không hỏi được MLflow |
