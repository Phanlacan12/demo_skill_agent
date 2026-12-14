"""Cấu hình của skillops: dataclass dùng trong Python, nạp YAML bằng `ConfigLoader`.

YAML (nội suy ${VAR} / ${VAR:-mặc định} từ môi trường):

    cfg = ConfigLoader().load("skillops.yaml")

Python:

    cfg = SkillOpsConfig(
        skill=SkillConfig("x"), eval=EvalConfig(dataset="data/eval.jsonl")
    )

Đường dẫn tương đối (goldset, skill dir) tính theo `root`: thư mục chứa file YAML,
hoặc thư mục hiện tại khi tạo config bằng Python.

Hai vai trò, hai loại config:

- `SkillOpsConfig` (skillops.yaml): người phát triển skill, gồm kho, agent, eval.
- `ProjectConfig` (skillops/deploy/project.py): người deploy, gồm project, gateway,
  cách đóng gói API của từng skill.

`ServeConfig` là thứ API / service dùng khi phục vụ skill. Dev dựng nó từ
`SkillOpsConfig.serving()` để thử; deploy dựng nó từ `ProjectConfig.serve_config()`.
Bàn giao giữa hai bên chỉ là tên skill + version trong MLflow: agent đã eval được ghi
vào tag `agent` của version (AgentConfig.to_tag).
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, fields, replace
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

# Giá trị của agent.model (deepagent, SkillAgent) chọn một trong hai nhánh:
# - nhánh API (ApiSkillAgent, cần API key của provider):
#     "<provider>:<model>"  tên model LangChain, vd "anthropic:claude-sonnet-4-5";
#     "api"                 lấy `model` trong frontmatter SKILL.md của skill;
#     "offline"             model giả lập skillops/offline_model.py, không cần key.
# - nhánh Claude CLI (ClaudeCliSkillAgent, gọi `claude -p` của Claude Code đã đăng
#   nhập, không cần API key):
#     "claude-cli:<model>"  vd "claude-cli:sonnet";
#     "claude-cli"          lấy `model` trong SKILL.md (không có: model mặc định).
OFFLINE_MODEL = "offline"
API_MODEL = "api"
CLAUDE_CLI_MODEL = "claude-cli"
DEFAULT_SYSTEM_PROMPT = (
    "Bạn là trợ lý AI. Luôn dùng skill phù hợp và trả lời đúng định dạng skill yêu cầu."
)
DEFAULT_CONFIG_FILE = "skillops.yaml"
# tag của version ghi agent đã dùng khi eval chính thức (eval --version)
AGENT_TAG = "agent"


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
    `cls` (khóa `class` trong YAML): "scripts/file.py:Lop" tương đối với thư mục
    skill; Lop kế thừa `skillops.agent.BaseAgent`. Dùng khi skill không chạy được
    theo kiểu một câu text qua sandbox (vd skill đọc cả tài liệu và source code).
    File nằm trong skill nên được đánh version và kiểm digest cùng skill. Bỏ trống:
    deepagent (`SkillAgent`), nhánh API hay Claude CLI tùy `model` (xem
    OFFLINE_MODEL / CLAUDE_CLI_MODEL ở đầu module); tool của deepagent giới hạn theo
    `allowed-tools` trong SKILL.md.
    `options`: tham số tự do cho agent (đường dẫn dữ liệu, chế độ...), ghi vào tag
    `agent` cùng các trường khác để prod chạy đúng điều kiện đã eval.
    """

    model: str = OFFLINE_MODEL
    system_prompt: str = DEFAULT_SYSTEM_PROMPT
    script_timeout_s: int = 30
    output: str = "json"
    cls: str | None = None
    options: Mapping[str, Any] = field(default_factory=dict)

    def to_tag(self) -> str:
        """JSON ghi vào tag `agent` của version (agent đã eval)."""
        return json.dumps(
            {f.name: getattr(self, f.name) for f in fields(self)}, ensure_ascii=False
        )

    @classmethod
    def from_tag(cls, raw: str) -> AgentConfig:
        """Đọc lại tag `agent`; khóa lạ bị bỏ qua (tag do bản skillops khác ghi)."""
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError(f"Tag {AGENT_TAG} không phải JSON object: {raw[:100]}")
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in known})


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
    trace:  ghi trace của agent cho từng mẫu (MLflow Tracing, tab Traces của run):
            từng lượt model, tool call, kết quả script. Chỉ deepagent (SkillAgent).
    input_field: tên cột đưa cho agent, hoặc danh sách cột (agent nhận một JSON
            object {cột: giá trị}).
    expected_field: tên cột đáp án; danh sách cột hoặc mapping {khóa: cột} (đáp
            án là dict, scorer chọn khóa bằng expected_key); None: không có đáp án.
    """

    dataset: str | Path
    input_field: str | tuple[str, ...] = "text"
    expected_field: str | tuple[str, ...] | Mapping[str, str] | None = "label"
    scorers: Sequence[Any] = ()
    gate: Mapping[str, Any] = field(default_factory=dict)
    compare_metric: str | None = None
    log_source: bool = True
    log_dataset: bool = True
    trace: bool = False


@dataclass(frozen=True)
class ApiConfig:
    """Cách đóng gói skill thành API (người deploy khai báo trong file project).

    `cls`: "module:Class" kế thừa `skillops.api.SkillAPI` (khóa `class` trong YAML).
    Bỏ trống: SkillAPI gốc.
    `input_field`: trường của request mang văn bản đưa cho agent; danh sách trường
    thì agent nhận một JSON object {trường: giá trị} (cùng dạng với goldset nhiều cột).
    """

    cls: str | None = None
    input_field: str | tuple[str, ...] = "text"
    host: str = "0.0.0.0"
    port: int = 8000


@dataclass(frozen=True)
class LogConfig:
    """Bỏ trống thì lấy LOG_LEVEL / LOG_FORMAT trong môi trường (mặc định INFO/text)."""

    level: str | None = None
    format: str | None = None


class RootedPaths:
    """Đường dẫn tương đối tính theo `root` (thư mục chứa file YAML).

    Dùng chung cho SkillOpsConfig, ServeConfig và ProjectConfig.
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
    """Config của một skill (người phát triển skill): kho, agent, eval, log.

    Không có phần API: đóng gói API là việc của người deploy (file project).
    root: thư mục gốc để tính đường dẫn tương đối (thư mục chứa YAML).
    config_file: file YAML đã nạp (None khi tạo bằng Python).
    """

    skill: SkillConfig
    eval: EvalConfig
    mlflow: MlflowConfig = field(default_factory=MlflowConfig)
    agent: AgentConfig = field(default_factory=AgentConfig)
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

    def serving(self, api: ApiConfig | None = None) -> ServeConfig:
        """ServeConfig để dev thử API (`skillops --config S serve`).

        Dùng agent trong config này; api bỏ trống: SkillAPI gốc (/v1/invoke).
        """
        return ServeConfig(
            skill=self.skill,
            mlflow=self.mlflow,
            api=api or ApiConfig(),
            agent=self.agent,
            log=self.log,
            root=self.root,
        )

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


@dataclass(frozen=True)
class ServeConfig(RootedPaths):
    """Config để phục vụ một skill qua API (SkillRegistry, SkillService, SkillAPI).

    agent: None (khi deploy) -> lấy agent đã eval trong tag `agent` của version
           được nạp; có giá trị (dev thử) -> dùng đúng agent đó.
    model_override: người deploy thay model đã eval (vd key / provider của prod).
    root: thư mục để import `api.cls` (thư mục chứa file project khi deploy).
    """

    skill: SkillConfig
    mlflow: MlflowConfig = field(default_factory=MlflowConfig)
    api: ApiConfig = field(default_factory=ApiConfig)
    agent: AgentConfig | None = None
    model_override: str | None = None
    log: LogConfig = field(default_factory=LogConfig)
    root: Path = field(default_factory=Path.cwd)

    def as_log_fields(self) -> dict:
        """Các trường an toàn để ghi log (không có mật khẩu)."""
        model = self.agent.model if self.agent else "theo tag agent của version"
        return {
            "tracking_uri": self.mlflow.tracking_uri,
            "skill": self.skill.uri(),
            "api_class": self.api.cls or "skillops.api:SkillAPI",
            "model": self.model_override or model,
        }


# ---------- nạp từ YAML ----------
class ConfigLoader(metaclass=Singleton):
    """Singleton: nạp .env (mỗi file một lần), dựng SkillOpsConfig từ YAML / dict.

    Lỗi config được báo sớm, lúc nạp, với thông báo rõ ràng.
    """

    VAR = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-(.*?))?\}")
    SECTIONS = ("mlflow", "skill", "agent", "eval", "log")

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
        if "api" in data:
            raise ValueError(
                "Mục `api` không thuộc config của skill: đóng gói API là việc của "
                "người deploy, khai báo ở `skills.<tên>.api` trong file project"
            )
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
            agent=self.build_agent(data.get("agent")),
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
        for flag in ("log_source", "log_dataset", "trace"):
            if isinstance(ev.get(flag), str):
                ev[flag] = ev[flag].lower() in ("1", "true", "yes")
        ev["scorers"] = tuple(ev.get("scorers") or ())
        ev["gate"] = dict(ev.get("gate") or {})
        if "input_field" in ev:
            ev["input_field"] = self.field_spec(ev["input_field"], "eval.input_field")
        if "expected_field" in ev:
            ev["expected_field"] = self.field_spec(
                ev["expected_field"], "eval.expected_field", allow_map=True
            )
        return EvalConfig(**ev)

    @staticmethod
    def field_spec(value: Any, name: str, allow_map: bool = False) -> Any:
        """Tên cột / danh sách tên cột (/ mapping khóa -> cột) đã kiểm kiểu.

        Danh sách một phần tử coi như một cột; danh sách thành tuple (frozen).
        """
        if value is None and allow_map:
            return None
        if isinstance(value, str) and value:
            return value
        if allow_map and isinstance(value, Mapping):
            if value and all(
                isinstance(k, str) and k and isinstance(v, str) and v
                for k, v in value.items()
            ):
                return dict(value)
        elif isinstance(value, (list, tuple)) and value:
            if all(isinstance(v, str) and v for v in value):
                return value[0] if len(value) == 1 else tuple(value)
        kinds = "tên cột, danh sách tên cột" + (
            ", mapping {khóa: cột} hoặc null" if allow_map else ""
        )
        raise ValueError(f"{name} phải là {kinds}; nhận {value!r}")

    def build_api(self, data: Any, name: str = "api") -> ApiConfig:
        """Dựng ApiConfig từ một mục YAML (khóa `class` thành trường `cls`)."""
        api = self.section(ApiConfig, data, name, rename={"class": "cls"})
        self.cast_fields(api, port=int)
        if "input_field" in api:
            api["input_field"] = self.field_spec(
                api["input_field"], f"{name}.input_field"
            )
        return ApiConfig(**api)

    def build_agent(self, data: Any, name: str = "agent") -> AgentConfig:
        """Dựng AgentConfig từ một mục YAML (khóa `class` thành trường `cls`)."""
        agent = self.section(AgentConfig, data, name, rename={"class": "cls"})
        self.cast_fields(agent, script_timeout_s=int)
        if agent.get("output", "json") not in ("json", "text"):
            raise ValueError(f"{name}.output chỉ nhận json hoặc text")
        if agent.get("options") is not None and not isinstance(
            agent["options"], Mapping
        ):
            raise ValueError(f"{name}.options phải là mapping")
        agent["options"] = dict(agent.get("options") or {})
        return AgentConfig(**agent)

    @staticmethod
    def cast_fields(data: dict[str, Any], **types: type) -> None:
        """Chuyển kiểu các khóa có trong data (giá trị từ ${VAR} là chuỗi)."""
        for key, cast in types.items():
            if key in data:
                data[key] = cast(data[key])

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
