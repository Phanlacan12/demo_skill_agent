"""Cấu hình của skillops: dataclass dùng trong Python, nạp YAML bằng `ConfigLoader`.

YAML (nội suy ${VAR} / ${VAR:-mặc định} từ môi trường):

    cfg = ConfigLoader().load("skillops.yaml")

Python:

    cfg = SkillOpsConfig(
        skill=SkillConfig("x"), eval=EvalConfig(dataset="data/eval.jsonl")
    )

Đường dẫn tương đối (goldset, skill dir, log_dir) tính theo `root`: thư mục chứa
file YAML, hoặc thư mục hiện tại khi tạo config bằng Python.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, fields, replace
from enum import StrEnum
from pathlib import Path
from typing import Any

import yaml
from dotenv import find_dotenv, load_dotenv

from skillops.utils import Singleton

# mlflow in gợi ý / URL ra stdout ngay khi import; stdout của CLI chỉ dành cho kết
# quả lệnh. Module này được nạp trước mọi chỗ import mlflow (skillops/__init__.py
# import nó đầu tiên).
os.environ.setdefault("MLFLOW_SUPPRESS_PRINTING_URL_TO_STDOUT", "true")
os.environ.setdefault("MLFLOW_DISABLE_AGENT_HINT", "1")

# Giá trị đặc biệt của agent.model: model giả lập skillops/offline_model.py, không
# cần API key. Giá trị khác là tên model LangChain dạng "<provider>:<model>",
# vd "anthropic:claude-sonnet-4-5".
OFFLINE_MODEL = "offline"
DEFAULT_SYSTEM_PROMPT = (
    "Bạn là trợ lý AI. Luôn dùng skill phù hợp và trả lời đúng định dạng skill yêu cầu."
)
DEFAULT_CONFIG_FILE = "skillops.yaml"


class RolloutStrategy(StrEnum):
    """Cách chuyển traffic sang bản mới khi `skillops deploy` (deploy.strategy)."""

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


# ---------- các phần của config ----------
@dataclass(frozen=True)
class MlflowConfig:
    """Kết nối MLflow.

    `env`: biến môi trường cần cho mlflow/boto (vd MLFLOW_S3_ENDPOINT_URL), được
    đặt khi gọi `apply()`.
    """

    tracking_uri: str = "http://localhost:5001"
    experiment: str = "skillops"
    env: Mapping[str, str] = field(default_factory=dict)

    def apply(self) -> None:
        """Đặt tracking URI và `env` vào os.environ (mlflow đọc từ môi trường)."""
        os.environ["MLFLOW_TRACKING_URI"] = self.tracking_uri
        for k, v in self.env.items():
            if v not in (None, ""):
                os.environ[k] = str(v)
        import mlflow

        mlflow.set_tracking_uri(self.tracking_uri)


@dataclass(frozen=True)
class SkillConfig:
    """Tên skill trong MLflow Skill Registry và alias được serve."""

    name: str
    alias: str = "prod"

    def uri(self, ref: str | int | None = None) -> str:
        """skills:/<name>/<version> nếu ref là số, ngược lại skills:/<name>@<alias>.

        ref bỏ trống: alias trong config (alias được serve).
        """
        ref = str(self.alias if ref is None else ref)
        return (
            f"skills:/{self.name}/{ref}"
            if ref.isdigit()
            else f"skills:/{self.name}@{ref}"
        )


@dataclass(frozen=True)
class AgentConfig:
    """Agent dựng từ skill.

    `output="json"`: tách JSON trong câu trả lời; `"text"`: giữ nguyên câu trả lời.
    """

    model: str = OFFLINE_MODEL
    system_prompt: str = DEFAULT_SYSTEM_PROMPT
    script_timeout_s: int = 30
    output: str = "json"


@dataclass(frozen=True)
class EvalConfig:
    """Cách chấm điểm và goldset.

    scorers: danh sách spec (dict/chuỗi trong YAML), instance Scorer, hàm Python
             hoặc scorer của `mlflow.genai.scorers`. Bỏ trống: valid_json +
             exact_match.
    gate:    ngưỡng để promote: `{metric: số}` (tối thiểu) hoặc
             `{metric: {min: .., max: ..}}`.
    compare_metric: metric để so với bản đang mang alias; bản mới thấp hơn thì
             không promote.
    log_source: eval local lưu kèm thư mục skill đã chấm (skill_src/).
    log_dataset: lưu bản sao goldset (eval/dataset/) và mục Datasets của run.
    """

    dataset: str | Path
    input_field: str = "text"
    expected_field: str | None = "label"
    scorers: Sequence[Any] = ()
    gate: Mapping[str, Any] = field(default_factory=dict)
    compare_metric: str | None = None
    log_source: bool = True
    log_dataset: bool = True


@dataclass(frozen=True)
class ApiConfig:
    """Cách serve API.

    `cls`: "module:Class" kế thừa `skillops.api.SkillAPI` (khóa `class` trong YAML).
    Bỏ trống: SkillAPI gốc.
    """

    cls: str | None = None
    host: str = "0.0.0.0"
    port: int = 8000


@dataclass(frozen=True)
class CanaryConfig:
    """Chiến lược canary (mục `deploy.canary`).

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
class DeployConfig:
    """Triển khai qua gateway (`skillops gateway` / `deploy` / `status` / `rollback`).

    redis_url:        trạng thái service (routing, tiến trình API, heartbeat, khóa).
    strategy:         bluegreen | canary (lệnh deploy ghi đè được bằng --strategy).
    gateway_host/port: điểm vào cố định cho client.
    api_port_range:   cổng cho từng tiến trình API (chỉ mở 127.0.0.1).
    canary:           CanaryConfig (các bước %, thời gian mỗi bước, ngưỡng lỗi).
    health_timeout_s: chờ API mới trả /health đúng version + digest.
    smoke_samples:    số câu đầu của goldset gọi thử API mới trước khi chuyển traffic.
    drain_timeout_s:  chờ request đang chạy trên bản cũ xong rồi mới tắt.
    log_dir:          log của từng tiến trình API (<log_dir>/<deploy_id>.log).
    """

    redis_url: str = "redis://localhost:6379/0"
    strategy: str = RolloutStrategy.BLUEGREEN.value
    gateway_host: str = "0.0.0.0"
    gateway_port: int = 8000
    api_port_range: tuple[int, int] = (8101, 8199)
    canary: CanaryConfig = field(default_factory=CanaryConfig)
    health_timeout_s: float = 120.0
    smoke_samples: int = 3
    drain_timeout_s: float = 30.0
    log_dir: str = "logs"


@dataclass(frozen=True)
class LogConfig:
    """Bỏ trống thì lấy LOG_LEVEL / LOG_FORMAT trong môi trường (mặc định INFO/text)."""

    level: str | None = None
    format: str | None = None


class RootedPaths:
    """Đường dẫn tương đối tính theo `root` (thư mục chứa file YAML).

    Dùng chung cho config của skill (SkillOpsConfig) và của project (ProjectConfig).
    """

    root: Path

    def resolve(self, path: str | Path) -> Path:
        """Đường dẫn tương đối tính theo root (thư mục chứa file YAML)."""
        p = Path(path)
        return p if p.is_absolute() else (self.root / p).resolve()

    def relpath(self, path: str | Path) -> str:
        """Đường dẫn để ghi log/tag: tương đối với root nếu nằm trong root."""
        p = Path(path).resolve()
        return (
            p.relative_to(self.root).as_posix()
            if p.is_relative_to(self.root)
            else str(p)
        )


@dataclass(frozen=True)
class SkillOpsConfig(RootedPaths):
    """Toàn bộ config của một skill: kho, agent, cách chấm, API, triển khai, log.

    root: thư mục gốc để tính đường dẫn tương đối (thư mục chứa YAML).
    config_file: file YAML đã nạp (None khi tạo bằng Python); `skillops deploy`
    cần nó để bật tiến trình API dùng đúng config này.
    """

    skill: SkillConfig
    eval: EvalConfig
    mlflow: MlflowConfig = field(default_factory=MlflowConfig)
    agent: AgentConfig = field(default_factory=AgentConfig)
    api: ApiConfig = field(default_factory=ApiConfig)
    deploy: DeployConfig = field(default_factory=DeployConfig)
    log: LogConfig = field(default_factory=LogConfig)
    root: Path = field(default_factory=Path.cwd)
    config_file: Path | None = None

    @property
    def dataset_path(self) -> Path:
        """Đường dẫn tuyệt đối của goldset."""
        return self.resolve(self.eval.dataset)

    def with_overrides(self, **sections: Mapping[str, Any]) -> SkillOpsConfig:
        """Bản sao config, đổi vài trường: cfg.with_overrides(agent={"model": "x"})."""
        changed = {
            name: replace(getattr(self, name), **values)
            for name, values in sections.items()
        }
        return replace(self, **changed)

    def as_log_fields(self) -> dict:
        """Các trường an toàn để ghi log (không có mật khẩu)."""
        return {
            "tracking_uri": self.mlflow.tracking_uri,
            "experiment": self.mlflow.experiment,
            "skill": self.skill.uri(),
            "model": self.agent.model,
        }

    def __repr__(self) -> str:
        """Tóm tắt config để in / log, không có giá trị bí mật."""
        return (
            f"SkillOpsConfig(tracking_uri={self.mlflow.tracking_uri!r}, "
            f"experiment={self.mlflow.experiment!r}, skill={self.skill.uri()!r}, "
            f"model={self.agent.model!r}, dataset={str(self.eval.dataset)!r})"
        )


# ---------- nạp từ YAML ----------
class ConfigLoader(metaclass=Singleton):
    """Singleton: nạp .env (mỗi file một lần), dựng SkillOpsConfig từ YAML / dict.

    Lỗi config được báo sớm, lúc nạp, với thông báo rõ ràng.
    """

    VAR = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-(.*?))?\}")
    SECTIONS = ("mlflow", "skill", "agent", "eval", "api", "deploy", "log")

    def __init__(self) -> None:
        """Chưa nạp file .env nào."""
        self.loaded_env_files: set[str] = set()

    def load(
        self,
        path: str | Path | None = None,
        overrides: Mapping[str, Any] | None = None,
        env_file: str | Path | bool | None = None,
    ) -> SkillOpsConfig:
        """Nạp config từ YAML.

        path:      file YAML; bỏ trống thì lấy SKILLOPS_CONFIG hoặc ./skillops.yaml.
        overrides: dict lồng nhau ghi đè lên YAML,
                   vd {"agent": {"model": "anthropic:claude-sonnet-4-5"}}.
        env_file:  file .env nạp trước khi nội suy (không ghi đè biến đã có).
                   Bỏ trống / True: .env cạnh file YAML, không có thì tìm .env từ
                   thư mục hiện tại đi lên. False: không nạp.
        """
        path = Path(
            path or os.getenv("SKILLOPS_CONFIG") or DEFAULT_CONFIG_FILE
        ).resolve()
        cfg = self.from_dict(self.read(path, overrides, env_file), root=path.parent)
        return replace(cfg, config_file=path)

    def read(
        self,
        path: Path,
        overrides: Mapping[str, Any] | None = None,
        env_file: str | Path | bool | None = None,
    ) -> dict[str, Any]:
        """Đọc file YAML: nạp .env, gộp overrides, nội suy ${VAR} -> dict.

        Dùng chung cho config của skill và của project.
        """
        if not path.is_file():
            raise FileNotFoundError(f"Không thấy file config {path}")
        if env_file is None or env_file is True:
            env_file = (
                path.parent / ".env"
                if (path.parent / ".env").is_file()
                else find_dotenv(usecwd=True)
            )
        if env_file:
            self.load_env(str(env_file))
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if not isinstance(raw, dict):
            raise ValueError(f"{path}: config phải là mapping YAML")
        return self.interpolate(self.merge(raw, overrides or {}))

    def load_env(self, env_file: str) -> None:
        """Nạp file .env một lần (không ghi đè biến đã đặt sẵn trong shell)."""
        key = str(Path(env_file).resolve())
        if key not in self.loaded_env_files:
            load_dotenv(key)
            self.loaded_env_files.add(key)

    def interpolate(self, value: Any) -> Any:
        """Thay ${VAR} / ${VAR:-mặc định} bằng biến môi trường, đệ quy trong dict/list.

        Thiếu biến và không có mặc định -> ValueError.
        """
        if isinstance(value, dict):
            return {k: self.interpolate(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.interpolate(v) for v in value]
        if isinstance(value, str):
            return self.VAR.sub(self._env_value, value)
        return value

    @staticmethod
    def _env_value(match: re.Match) -> str:
        """Giá trị thay cho một ${VAR} / ${VAR:-mặc định}; thiếu biến -> lỗi."""
        name, default = match.group(1), match.group(2)
        if name in os.environ:
            return os.environ[name]
        if default is None:
            raise ValueError(
                f"Config dùng ${{{name}}} nhưng biến môi trường {name} chưa được đặt"
            )
        return default

    @classmethod
    def merge(cls, base: Mapping[str, Any], override: Mapping[str, Any]) -> dict:
        """Gộp dict lồng nhau: override thắng."""
        out = dict(base)
        for k, v in override.items():
            out[k] = cls.merge(out.get(k) or {}, v) if isinstance(v, Mapping) else v
        return out

    @staticmethod
    def section(
        section_cls: type, data: Any, name: str, rename: Mapping[str, str] | None = None
    ) -> dict:
        """Kiểm một mục của YAML là mapping chỉ chứa trường của section_cls.

        rename: đổi tên khóa YAML sang tên trường (vd class -> cls).
        """
        if data is None:
            data = {}
        if not isinstance(data, Mapping):
            raise ValueError(f"Mục `{name}` trong config phải là mapping")
        data = dict(data)
        for src, dst in (rename or {}).items():
            if src in data:
                data[dst] = data.pop(src)
        allowed = {f.name for f in fields(section_cls)}
        if unknown := sorted(set(data) - allowed):
            raise ValueError(
                f"Mục `{name}` có khóa không hỗ trợ: {unknown} "
                f"(hỗ trợ: {sorted(allowed)})"
            )
        return data

    def from_dict(
        self, data: Mapping[str, Any], root: str | Path | None = None
    ) -> SkillOpsConfig:
        """Dựng SkillOpsConfig từ dict đã nội suy, kiểm lỗi sớm."""
        if unknown := sorted(set(data) - set(self.SECTIONS)):
            raise ValueError(
                f"Config có mục không hỗ trợ: {unknown} "
                f"(hỗ trợ: {sorted(self.SECTIONS)})"
            )
        skill = self.section(SkillConfig, data.get("skill"), "skill")
        if not skill.get("name"):
            raise ValueError(
                "Config thiếu skill.name (tên skill trong MLflow Skill Registry)"
            )
        cfg = SkillOpsConfig(
            skill=SkillConfig(**skill),
            eval=self._eval(data.get("eval")),
            mlflow=MlflowConfig(
                **self.section(MlflowConfig, data.get("mlflow"), "mlflow")
            ),
            agent=self._agent(data.get("agent")),
            api=self._api(data.get("api")),
            deploy=self._deploy(data.get("deploy")),
            log=LogConfig(**self.section(LogConfig, data.get("log"), "log")),
            root=Path(root or Path.cwd()).resolve(),
        )
        self.validate(cfg)
        return cfg

    def _eval(self, data: Any) -> EvalConfig:
        """Dựng EvalConfig từ mục `eval`; bắt buộc có dataset."""
        ev = self.section(EvalConfig, data, "eval")
        if not ev.get("dataset"):
            raise ValueError("Config thiếu eval.dataset (đường dẫn goldset)")
        for flag in ("log_source", "log_dataset"):
            if isinstance(ev.get(flag), str):
                ev[flag] = ev[flag].lower() in ("1", "true", "yes")
        ev["scorers"] = tuple(ev.get("scorers") or ())
        ev["gate"] = dict(ev.get("gate") or {})
        return EvalConfig(**ev)

    def _agent(self, data: Any) -> AgentConfig:
        """Dựng AgentConfig từ mục `agent`; output chỉ nhận json / text."""
        agent = self.section(AgentConfig, data, "agent")
        if "script_timeout_s" in agent:
            agent["script_timeout_s"] = int(agent["script_timeout_s"])
        if agent.get("output", "json") not in ("json", "text"):
            raise ValueError("agent.output chỉ nhận json hoặc text")
        return AgentConfig(**agent)

    def _api(self, data: Any) -> ApiConfig:
        """Dựng ApiConfig từ mục `api` (khóa `class` thành trường `cls`)."""
        api = self.section(ApiConfig, data, "api", rename={"class": "cls"})
        if "port" in api:
            api["port"] = int(api["port"])
        return ApiConfig(**api)

    def _deploy(self, data: Any) -> DeployConfig:
        """Dựng DeployConfig từ mục `deploy`; số đọc được cả từ chuỗi (${VAR})."""
        dep = self.section(DeployConfig, data, "deploy")
        self.cast_fields(
            dep,
            gateway_port=int,
            smoke_samples=int,
            health_timeout_s=float,
            drain_timeout_s=float,
        )
        strategy = str(dep.get("strategy", RolloutStrategy.BLUEGREEN)).lower()
        if strategy not in tuple(RolloutStrategy):
            raise ValueError(
                f"deploy.strategy={strategy!r}, chỉ nhận: "
                f"{', '.join(s.value for s in RolloutStrategy)}"
            )
        dep["strategy"] = strategy
        if "api_port_range" in dep:
            dep["api_port_range"] = self.port_range(dep["api_port_range"])
        dep["canary"] = self._canary(dep.get("canary"))
        return DeployConfig(**dep)

    def _canary(self, data: Any) -> CanaryConfig:
        """Dựng CanaryConfig từ mục `deploy.canary`."""
        canary = self.section(CanaryConfig, data, "deploy.canary")
        self.cast_fields(
            canary, step_interval_s=float, max_error_rate=float, min_requests=int
        )
        if "steps" in canary:
            canary["steps"] = self.canary_steps(canary["steps"])
        return CanaryConfig(**canary)

    @staticmethod
    def cast_fields(data: dict[str, Any], **types: type) -> None:
        """Chuyển kiểu các khóa có trong data (giá trị từ ${VAR} là chuỗi)."""
        for key, cast in types.items():
            if key in data:
                data[key] = cast(data[key])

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
            raise ValueError(
                f"deploy.api_port_range={raw!r} phải là `đầu-cuối`, vd 8101-8199"
            )
        return ports[0], ports[1]

    @staticmethod
    def canary_steps(raw: Any) -> tuple[int, ...]:
        """`10,50,100` hoặc [10, 50] -> tăng dần trong (0, 100], bước cuối là 100."""
        parts = raw.replace(" ", "").split(",") if isinstance(raw, str) else raw
        steps = [int(s) for s in parts if str(s) != ""]
        valid = all(0 < s <= 100 for s in steps) and steps == sorted(set(steps))
        if not steps or not valid:
            raise ValueError(
                f"deploy.canary.steps={raw!r} phải là các số tăng dần trong "
                "(0, 100], vd 10,50,100"
            )
        return tuple(steps if steps[-1] == 100 else [*steps, 100])

    @staticmethod
    def validate(cfg: SkillOpsConfig) -> None:
        """Kiểm scorer và gate.

        Báo lỗi khi: type scorer lạ, tên scorer trùng, gate hoặc compare_metric
        tham chiếu metric không tồn tại.
        """
        from skillops.evaluation.gate import Gate
        from skillops.evaluation.scorers import ScorerFactory

        names = [
            s.name for s in ScorerFactory().build_all(cfg.eval.scorers, cfg.root)
        ] + ["latency_p50_ms"]
        gate = Gate.from_config(cfg.eval.gate, cfg.eval.compare_metric)
        if missing := sorted(set(gate.metrics) - set(names)):
            raise ValueError(
                f"eval.gate dùng metric không có scorer nào sinh ra: {missing} "
                f"(đang có: {names})"
            )
        if gate.compare_metric and gate.compare_metric not in names:
            raise ValueError(
                f"eval.compare_metric={gate.compare_metric!r} "
                f"không phải metric nào trong {names}"
            )
