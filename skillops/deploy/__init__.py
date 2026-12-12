"""Triển khai skill thành API qua gateway: blue-green, canary, rollback, status.

    skillops gateway                  # điểm vào cố định cho client
    skillops deploy [--strategy ...]  # dựng API mới -> kiểm tra -> chuyển traffic
    skillops status | rollback | undeploy

Các module (cần extra `[deploy]`: redis, httpx; gateway cần thêm `[api]`):

    runtime   DeployRuntime: tiến trình API được ghim version (biến môi trường)
    state     StateStore: trạng thái service trong Redis
    launcher  ProcessLauncher: bật / tắt tiến trình `skillops serve` cho một version
    checks    RolloutChecks: health check, smoke test, theo dõi canary
    deployer  Deployer: quy trình deploy / rollback / undeploy
    status    StatusReport: ảnh chụp trạng thái service
    gateway   Gateway, GatewayApp: chuyển request tới bản stable / canary

Package này không import gì lúc nạp: `skillops.api` dùng `runtime` mà không kéo
theo redis.
"""
