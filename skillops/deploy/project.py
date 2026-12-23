"""Config của một project (người deploy): mỗi project một gateway riêng.

Người deploy giữ mỗi project một file YAML. File này đủ để deploy, không cần gì
của người viết skill: skill được lấy từ MLflow theo tên + version (agent đã eval
nằm trong tag của version).

    project: van-thu                    # tên project (namespace trong Redis)
    mlflow: {tracking_uri: ${MLFLOW_TRACKING_URI:-http://localhost:5001}}
    redis_url: ${REDIS_URL:-redis://localhost:6379/0}
    gateway: {host: 0.0.0.0, port: 8000, public_url: http://gw.example:8000}
    api_port_range: 8101-8199           # cổng cho các tiến trình agent của project
    rollout:
      strategy: bluegreen               # bluegreen | canary
      canary: {steps: [10, 50, 100], step_interval_s: 30}
    skills:
      doi-soat-yeu-cau:
        alias: prod
        a2a:                            # agent A2A mà BE thấy (A2AConfig)
          agent_code: doi-soat-yeu-cau
          agent_version: 1.0.0          # đổi khai báo của skill -> tăng
          max_active_tasks: 2
          api_keys: ["${A2A_KEY}", "${A2A_KEY_OLD:-}"]
          private_key_file: ${AGENT_LLM_PRIVATE_KEY_FILE}
          smoke_commands: [smoke/lenh-1.yaml]
          llm: direct                   # direct: directLlm của lệnh | agent: model của agent
    log: {level: INFO, format: text, dir: logs}   # dir: log từng tiến trình agent

    skillops --project van-thu.yaml deploy --skill doi-soat-yeu-cau
    skillops --project van-thu.yaml gateway

BE đăng ký `<gateway.public_url>/<skill>/<agent_version>/` (docs/chuan-hoa-a2a.md,
mục 2): một agent; bản build nào phục vụ là việc nội bộ của gateway.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from enum import StrEnum
from pathlib import Path
from typing import Any

from skillops.config import (
    A2AConfig,
    ConfigLoader,
    LogConfig,
    MlflowConfig,
    RootedPaths,
    ServeConfig,
    SkillConfig,
)
from skillops.utils import Singleton

DEFAULT_PROJECT_FILE = "project.yaml"
NAME = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
# tiền tố dành cho route của chính gateway (/gateway/health, /gateway/status)
RESERVED_NAMES = frozenset({"gateway"})


class RolloutStrategy(StrEnum):
    """Cách chuyển traffic sang bản mới khi `skillops deploy` (rollout.strategy)."""

    BLUEGREEN = "bluegreen"  # bản mới khỏe -> chuyển 100% traffic một lần
    CANARY = "canary"  # chuyển dần theo canary.steps (%), theo dõi tỉ lệ lỗi

    @classmethod
    def parse(cls, value: str, where: str) -> RolloutStrategy:
        """Chuỗi -> RolloutStrategy; giá trị lạ -> ValueError nêu rõ chỗ sai."""
        value = str(value).lower()
        if value not in tuple(cls):
            raise ValueError(
                f"{where}={value!r}, chỉ nhận: {', '.join(s.value for s in cls)}"
            )
        return cls(value)


@dataclass(frozen=True)
class CanaryConfig:
    """Chiến lược canary (mục `rollout.canary`).

    steps:           các mức % traffic qua bản mới, tăng dần, bước cuối luôn là 100.
    step_interval_s: mỗi bước chờ bao lâu.
    max_error_rate:  tỉ lệ lỗi của bản mới vượt ngưỡng thì rút lại...
    min_requests:    ...khi đã có ít nhất chừng này request qua bản mới.
    """

    steps: tuple[int, ...] = (10, 50, 100)
    step_interval_s: float = 30.0
    max_error_rate: float = 0.05
    min_requests: int = 5


@dataclass(frozen=True)
class RolloutConfig:
    """Cách triển khai bản mới (mục `rollout`), dùng cho mọi skill của project.

    strategy:         bluegreen | canary (lệnh deploy ghi đè được bằng --strategy).
    health_timeout_s: chờ API mới trả /health đúng version + digest.
    smoke_samples:    số câu đầu của goldset gọi thử API mới trước khi chuyển traffic.
    drain_timeout_s:  chờ request đang chạy trên bản cũ xong rồi mới tắt.
    request_timeout_s: timeout mỗi request HTTP mà deploy gửi tới API (smoke test);
                      agent gọi model chậm (vd Claude CLI, vài lượt mỗi request) cần
                      tăng lên.
    """

    strategy: RolloutStrategy = RolloutStrategy.BLUEGREEN
    canary: CanaryConfig = field(default_factory=CanaryConfig)
    health_timeout_s: float = 120.0
    smoke_samples: int = 3
    drain_timeout_s: float = 30.0
    request_timeout_s: float = 30.0


@dataclass(frozen=True)
class GatewayConfig:
    """Gateway riêng của project: mặt tiền của các agent (mục `gateway`).

    public_url: địa chỉ BE gọi tới (ghi vào card); bỏ trống: http://host:port.
    """

    host: str = "0.0.0.0"
    port: int = 8000
    public_url: str = ""


@dataclass(frozen=True)
class ProjectLogConfig(LogConfig):
    """Log của project (mục `log`): như LogConfig, thêm `dir` cho log từng API."""

    dir: str = "logs"


@dataclass(frozen=True)
class SkillPackaging:
    """Một skill trong project (mục `skills.<tên>`).

    alias: alias trong Skill Registry được deploy khi không chỉ --version.
    a2a:   agent A2A mà BE thấy: định danh, sức chứa, khoá, lệnh smoke.
    """

    alias: str = "prod"
    a2a: A2AConfig = field(default_factory=A2AConfig)


@dataclass(frozen=True)
class ProjectConfig(RootedPaths):
    """Config của một project: MLflow, Redis, gateway, cổng API, rollout, skill, log.

    root: thư mục chứa file YAML (log.dir và api.class tính theo đây).
    """

    project: str
    mlflow: MlflowConfig = field(default_factory=MlflowConfig)
    redis_url: str = "redis://localhost:6379/0"
    gateway: GatewayConfig = field(default_factory=GatewayConfig)
    api_port_range: tuple[int, int] = (8101, 8199)
    rollout: RolloutConfig = field(default_factory=RolloutConfig)
    skills: Mapping[str, SkillPackaging] = field(default_factory=dict)
    log: ProjectLogConfig = field(default_factory=ProjectLogConfig)
    root: Path = field(default_factory=Path.cwd)
    config_file: Path | None = None

    @property
    def log_path(self) -> Path:
        """Thư mục log của các tiến trình API."""
        return self.resolve(self.log.dir)

    def packaging(self, name: str) -> SkillPackaging:
        """Khai báo của skill `name`; không có: alias prod, chưa có mục a2a."""
        return self.skills.get(name) or SkillPackaging()

    def a2a(self, name: str) -> A2AConfig:
        """Mục a2a của skill, public_url = địa chỉ của nhóm trên gateway."""
        a2a = self.packaging(name).a2a
        url = f"{self.public_url}/{name}/{a2a.agent_version}"
        return replace(a2a, public_url=url)

    def group(self, name: str) -> str:
        """Nhóm định tuyến hiện hành của skill: `<skill>@<agent_version>`."""
        return f"{name}@{self.packaging(name).a2a.agent_version}"

    @property
    def public_url(self) -> str:
        """Địa chỉ BE gọi gateway (gateway.public_url, mặc định gateway_url)."""
        return (self.gateway.public_url or self.gateway_url).rstrip("/")

    def skill_config(self, name: str) -> SkillConfig:
        """Tên + alias của skill trong Skill Registry."""
        return SkillConfig(self.check_skill_name(name), self.packaging(name).alias)

    def serve_config(self, name: str) -> ServeConfig:
        """ServeConfig để phục vụ skill `name` thành agent A2A trong project.

        agent=None: agent đã eval (tag của version), LLM theo directLlm của lệnh.
        """
        return ServeConfig(
            skill=self.skill_config(name),
            mlflow=self.mlflow,
            agent=None,
            a2a=self.a2a(name),
            log=LogConfig(self.log.level, self.log.format),
            root=self.root,
        )

    @property
    def gateway_url(self) -> str:
        """Địa chỉ gateway (để in ra cho người dùng)."""
        host = "localhost" if self.gateway.host == "0.0.0.0" else self.gateway.host
        return f"http://{host}:{self.gateway.port}"

    def strategy(self, override: str | None) -> RolloutStrategy:
        """--strategy nếu có, không thì rollout.strategy."""
        if override:
            return RolloutStrategy.parse(override, "--strategy")
        return self.rollout.strategy

    def as_log_fields(self) -> dict[str, Any]:
        """Các trường an toàn để ghi log (không có mật khẩu)."""
        return {
            "project": self.project,
            "gateway": self.gateway_url,
            "tracking_uri": self.mlflow.tracking_uri,
        }

    @staticmethod
    def check_skill_name(name: str) -> str:
        """Tên skill dùng làm tiền tố đường dẫn trên gateway phải hợp lệ."""
        if not NAME.match(name) or name in RESERVED_NAMES:
            raise ValueError(
                f"skill.name={name!r} không dùng được làm đường dẫn trên gateway: "
                f"chỉ gồm chữ thường, số, - hoặc _ và khác {sorted(RESERVED_NAMES)}"
            )
        return name


class ProjectLoader(metaclass=Singleton):
    """Singleton: dựng ProjectConfig từ YAML / dict, báo lỗi config sớm."""

    SECTIONS = (
        "project",
        "mlflow",
        "redis_url",
        "gateway",
        "api_port_range",
        "rollout",
        "skills",
        "log",
    )

    def load(
        self,
        path: str | Path | None = None,
        overrides: Mapping[str, Any] | None = None,
        env_file: str | Path | bool | None = None,
    ) -> ProjectConfig:
        """Nạp project từ YAML (nội suy ${VAR}, .env như ConfigLoader.load).

        path bỏ trống: biến SKILLOPS_PROJECT, không có thì ./project.yaml.
        """
        path = Path(
            path or os.getenv("SKILLOPS_PROJECT") or DEFAULT_PROJECT_FILE
        ).resolve()
        data = ConfigLoader().read(path, overrides, env_file)
        return replace(self.from_dict(data, root=path.parent), config_file=path)

    def from_dict(
        self, data: Mapping[str, Any], root: str | Path | None = None
    ) -> ProjectConfig:
        """Dựng ProjectConfig từ dict đã nội suy."""
        if unknown := sorted(set(data) - set(self.SECTIONS)):
            raise ValueError(
                f"Project có mục không hỗ trợ: {unknown} "
                f"(hỗ trợ: {sorted(self.SECTIONS)})"
            )
        project = str(data.get("project") or "")
        if not NAME.match(project):
            raise ValueError(
                f"project={project!r}: cần tên project gồm chữ thường, số, - hoặc _"
            )
        loader = ConfigLoader()
        log_cfg = loader.section(ProjectLogConfig, data.get("log"), "log")
        out: dict[str, Any] = {
            "project": project,
            "mlflow": MlflowConfig(
                **loader.section(MlflowConfig, data.get("mlflow"), "mlflow")
            ),
            "gateway": self._gateway(data.get("gateway")),
            "rollout": self._rollout(data.get("rollout")),
            "skills": self._skills(data.get("skills")),
            "log": ProjectLogConfig(**log_cfg),
            "root": Path(root or Path.cwd()).resolve(),
        }
        if data.get("redis_url"):
            out["redis_url"] = str(data["redis_url"])
        if "api_port_range" in data:
            out["api_port_range"] = self.port_range(data["api_port_range"])
        return ProjectConfig(**out)

    @staticmethod
    def _skills(data: Any) -> dict[str, SkillPackaging]:
        """Mục `skills`: tên skill -> SkillPackaging (mục a2a đã kiểm)."""
        if data is None:
            return {}
        if not isinstance(data, Mapping):
            raise ValueError("Mục `skills` phải là mapping: <tên skill>: {a2a: ...}")
        loader = ConfigLoader()
        out = {}
        for name, raw in data.items():
            where = f"skills.{name}"
            pkg = loader.section(SkillPackaging, raw, where)
            a2a = loader.build_a2a(pkg.get("a2a"), f"{where}.a2a")
            if not a2a.agent_code:
                a2a = replace(a2a, agent_code=str(name))
            pkg["a2a"] = a2a
            out[ProjectConfig.check_skill_name(str(name))] = SkillPackaging(**pkg)
        return out

    @staticmethod
    def _gateway(data: Any) -> GatewayConfig:
        """Mục `gateway`."""
        gw = ConfigLoader().section(GatewayConfig, data, "gateway")
        ConfigLoader.cast_fields(gw, port=int)
        return GatewayConfig(**gw)

    def _rollout(self, data: Any) -> RolloutConfig:
        """Mục `rollout`; số đọc được cả từ chuỗi (${VAR})."""
        loader = ConfigLoader()
        ro = loader.section(RolloutConfig, data, "rollout")
        loader.cast_fields(
            ro,
            smoke_samples=int,
            health_timeout_s=float,
            drain_timeout_s=float,
            request_timeout_s=float,
        )
        if "strategy" in ro:
            ro["strategy"] = RolloutStrategy.parse(ro["strategy"], "rollout.strategy")
        canary = loader.section(CanaryConfig, ro.get("canary"), "rollout.canary")
        loader.cast_fields(
            canary, step_interval_s=float, max_error_rate=float, min_requests=int
        )
        if "steps" in canary:
            canary["steps"] = self.canary_steps(canary["steps"])
        ro["canary"] = CanaryConfig(**canary)
        return RolloutConfig(**ro)

    @staticmethod
    def port_range(raw: Any) -> tuple[int, int]:
        """`8101-8199` hoặc [8101, 8199] -> (8101, 8199); một số -> (n, n)."""
        if isinstance(raw, int):
            raw = [raw]
        parts = raw.split("-") if isinstance(raw, str) else list(raw)
        ports = [int(p) for p in parts if str(p).strip()]
        if len(ports) == 1:
            ports *= 2
        if len(ports) != 2 or not 0 < ports[0] <= ports[1] < 65536:
            raise ValueError(f"api_port_range={raw!r} phải là `đầu-cuối`, vd 8101-8199")
        return ports[0], ports[1]

    @staticmethod
    def canary_steps(raw: Any) -> tuple[int, ...]:
        """`10,50,100` hoặc [10, 50] -> tăng dần trong (0, 100], bước cuối là 100."""
        parts = raw.replace(" ", "").split(",") if isinstance(raw, str) else raw
        steps = [int(s) for s in parts if str(s) != ""]
        valid = all(0 < s <= 100 for s in steps) and steps == sorted(set(steps))
        if not steps or not valid:
            raise ValueError(
                f"rollout.canary.steps={raw!r} phải là các số tăng dần trong "
                "(0, 100], vd 10,50,100"
            )
        return tuple(steps if steps[-1] == 100 else [*steps, 100])
