"""Người deploy: deploy skill vào một project, mỗi project một gateway riêng.

Chỉ cần file project (và lớp API của người deploy, nếu có): skill lấy từ MLflow
theo tên + version, agent đã eval nằm trong tag của version.

    skillops --project van-thu.yaml deploy --skill phan-loai-van-ban
    skillops --project van-thu.yaml gateway      # /<tên skill>/...
    skillops --project van-thu.yaml status | undeploy

Các module (cần extra `[deploy]`: redis, httpx; gateway cần thêm `[api]`):

    project   ProjectConfig, ProjectLoader, SkillPackaging: config của project và
              cách đóng gói từng skill thành API
    registry  ProjectRegistry: tra version cần phục vụ, câu smoke test trên MLflow
    runtime   DeployRuntime: tiến trình API được ghim version (biến môi trường)
    state     StateStore, SkillState: trạng thái trong Redis, theo project và skill
    launcher  ProcessLauncher: bật / tắt tiến trình `skillops serve` cho một version
    checks    RolloutChecks: health check, smoke test, theo dõi canary
    deployer  Deployer, SkillRollout: quy trình deploy / rollback / undeploy
    status    StatusReport: ảnh chụp trạng thái một skill
    gateway   Gateway, GatewayApp: định tuyến /<tên skill>/... tới stable / canary

Package này không import gì lúc nạp: `skillops.api` dùng `runtime` và `skillops`
dùng `project` mà không kéo theo redis.
"""
