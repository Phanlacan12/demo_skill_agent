"""Luồng ship lên prod: deploy skill vào một project, mỗi project một gateway riêng.

    skillops --config skillops.yaml --project projects/van-thu.yaml deploy
    skillops --project projects/van-thu.yaml gateway      # /<tên skill>/...
    skillops --project projects/van-thu.yaml status | undeploy

Các module (cần extra `[deploy]`: redis, httpx; gateway cần thêm `[api]`):

    project   ProjectConfig, ProjectLoader: config của project
    registry  ProjectRegistry: tra version cần phục vụ trên MLflow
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
