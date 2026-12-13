# Phát triển thư viện skillops

[← README](../README.md)

Dành cho người sửa chính thư viện (không phải người dùng thư viện). Quy ước ghi log: [Chuẩn log](chuan-log.md).

**Mục lục:** [1. Kiến trúc code](#1-kiến-trúc-code) · [2. Chuẩn code và CI](#2-chuẩn-code-và-ci)

---

## 1. Kiến trúc code

| File | Nội dung |
|---|---|
| `skillops/config.py` | Config của người phát triển (`SkillOpsConfig`: `MlflowConfig`, `SkillConfig`, `AgentConfig`, `EvalConfig`, `LogConfig`), config để phục vụ (`ServeConfig`, `ApiConfig`), tag `agent` (`AgentConfig.to_tag` / `from_tag`), `RootedPaths`, `ConfigLoader` |
| `skillops/agent.py` | `SkillScriptBackend`, `ModelFactory`, `AgentResult`, `SkillAgent`(lớp gốc deepagent) với hai nhánh `ApiSkillAgent` / `ClaudeCliSkillAgent`, `SkillSpec` (frontmatter SKILL.md), `AllowedToolsMiddleware` |
| `skillops/claude_cli.py` | `ClaudeCli` (một lời gọi `claude -p`), `ClaudeCliChatModel` (chat model LangChain cho nhánh Claude CLI) |
| `skillops/offline_model.py` | Model giả lập |
| `skillops/registry.py` | `SkillRegistry`: thao tác với Skill Registry |
| `skillops/evaluation/` | `dataset.py` (goldset), `scorers.py`, `gate.py`, `runner.py` (`Evaluator`), `recipe.py` (ghi công thức eval, goldset lên run) |
| `skillops/pipeline.py` | `SkillOps`: register / eval (ghi metric + tag `agent`) / promote |
| `skillops/service.py` | `SkillService(ServeConfig)`: giữ agent của bản mang alias (hoặc version được ghim); agent lấy từ `ServeConfig.agent` hoặc tag `agent` của version |
| `skillops/api.py` | `SkillAPI(ServeConfig)` (base), `SkillAPIFactory` (`from_env`: project + skill, hoặc config của skill) |
| `skillops/deploy/` | `project.py` (config của project: `ProjectConfig`, `ProjectLoader`, `RolloutStrategy`, `SkillPackaging`: cách đóng gói từng skill, `serve_config(tên)`), `registry.py` (`ProjectRegistry`: tra version theo tên skill, câu smoke test từ run eval), `runtime.py` (`DeployRuntime`: version ghim, Redis cho heartbeat), `state.py` (`StateStore` theo project, `SkillState` theo skill, `RedisClients`), `launcher.py` (`ProcessLauncher`), `checks.py` (health, smoke, canary), `deps.py`, `deployer.py` (`Deployer`, `SkillRollout`), `status.py`, `gateway.py` (`Gateway`, `GatewayApp`: định tuyến `/<skill>/...`) |
| `skillops/cli.py`, `__main__.py` | `SkillOpsCLI`: lệnh `skillops` |
| `skillops/utils/` | `log.py` (chuẩn log), `singleton.py`, `imports.py` (`ObjectImporter`: nạp `module:attr`) |
| `examples/phan-loai-van-ban/` | Ví dụ theo vai: `phat-trien-skill/` (người phát triển: `skillops.yaml`, `skills/v1..v4`, `data/eval.jsonl`, `phan_loai_scorers.py`), `trien-khai/` (người deploy: `van-thu.yaml`, `thu-nghiem.yaml`, `classify_api.py`), `run_demo.sh`, `KICH-BAN-DEMO.md`, `README.md` |
| `tests/` | pytest, không cần MLflow server, Redis hay API key (registry / evaluator / mlflow / Redis / tiến trình API giả lập); `test_isolation.py` chạy luồng deploy chỉ với thư mục của người deploy |
| `setup.py`, `MANIFEST.in`, `requirements*.txt` | Đóng gói |
| `pyproject.toml`, `.flake8`, `Makefile` | Cấu hình công cụ, lệnh `make` |
| `.github/workflows/python_package.yaml` | CI |
| `docker-compose.yml`, `.env.example` | MLflow + Redis cho ví dụ, mẫu file `.env` |
| `README.md`, `docs/` | Tài liệu: README là trang mở đầu, chi tiết theo vai nằm trong `docs/` |

`skillops.deploy` không import gì lúc nạp package: `skillops.api` dùng `deploy.runtime` và `skillops` dùng
`deploy.project` mà không kéo theo redis, nên người phát triển skill không cần extra `[deploy]`.

## 2. Chuẩn code và CI

**Chuẩn code** (áp dụng cho mọi file Python, kể cả test, ví dụ và script của skill):

- Thành phần dùng chung là **singleton** (`metaclass=Singleton` / `ConfigSingleton`), logic đặt trong lớp, hạn
  chế hàm rời. Dataclass giá trị (config, `AgentResult`, `Score`, `DeployResult`), scorer, `SkillAgent` (mỗi skill
  một agent) và lớp con thuộc về một singleton (`SkillRollout`, `SkillState`, `RolloutChecks`, `StatusReport`,
  `TrafficCounters`) cố ý không
  phải singleton. Script trong skill là chương trình độc lập agent chạy, giữ dạng hàm.
- Mỗi dòng tối đa **88 ký tự**; mỗi file tối đa **800 dòng**.
- **Mọi module, lớp, hàm, phương thức** (kể cả private, `__init__`, hàm test) có docstring.
- Không tắt kiểm tra bằng comment: không `# noqa`, `# pylint: disable`, `# type: ignore`. Bắt lỗi theo danh sách
  lỗi cụ thể, không `except Exception` trừ chỗ dọn dẹp / ghi log rồi ném lại.

```bash
make style    # black + isort (88 ký tự) và flake8
make test     # flake8 + mypy + pytest + pylint (phải 10/10); script của từng bản skill được mypy/pylint riêng
make clean    # xóa cache
```

pylint chỉ tắt toàn cục 3 cảnh báo, ghi trong `pyproject.toml`: `too-few-public-methods`,
`import-outside-toplevel` (import trễ có chủ đích: mlflow, deepagents, uvicorn, redis nặng) và
`redefined-outer-name` (cách dùng fixture của pytest).

**CI** (`.github/workflows/python_package.yaml`) chạy cho **mọi pull request** (vào bất kỳ nhánh nào), mỗi push
vào `main`, và chạy tay được (`workflow_dispatch`); Python 3.11:

| Bước | Kiểm |
|---|---|
| Check line count | Mỗi file trong repo tối đa `MAX_LINES=800` dòng (trừ README, `*.md`, goldset `*.jsonl`) |
| Check lines of code changes | Tổng số dòng thêm + xóa so với nhánh đích của PR (push: so với `main`) tối đa `MAX_CHANGE_LINES=1500` (không tính `examples/`, `*.md`); vượt thì tách PR |
| Check no suppressed lint | Không có `# noqa`, `# pylint: disable`, `# type: ignore` trong file `.py` |
| Install dependencies | `make venv` (uv, cài `-e ".[api,deploy,dev]"`) |
| Định dạng | isort, black, YAML hợp lệ, cuối file, khoảng trắng cuối dòng |
| Make test | `make flake8`, `make mypy`, `make pytest`, `make pylint` |
