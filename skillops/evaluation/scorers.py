"""Scorer: chấm một câu trả lời của agent trên một mẫu goldset.

Metric của run = trung bình điểm các mẫu. Các loại scorer dùng chung một vòng chấm:

- built-in: exact_match, valid_json, json_schema, contains; với eval.mode=a2a:
            verdict_accuracy, a2a_result_valid (skillops.evaluation.a2a_eval);
- custom:   lớp kế thừa `Scorer` (hoặc instance), nạp từ "module:Lop";
- callable: hàm Python `fn(output, expected, case) -> số | bool | None`;
- mlflow:   scorer của `mlflow.genai.scorers` (Correctness, Guidelines, ... hoặc
            hàm gắn `@scorer`), gọi trực tiếp với inputs / outputs /
            expectations, không cần trace.

Trong YAML:

    scorers:
      - valid_json
      - {type: exact_match, output_key: don_vi, name: accuracy}
      - {type: exact_match, output_key: do_khan, expected_key: muc_khan}  # nhiều cột
      - {type: exact_match, name: dung_ca_ban_ghi}       # nhiều cột: mọi cột phải đúng
      - {type: json_schema, schema: assets/output-schema.json}   # theo thư mục skill
      - {type: custom, target: "my_scorers:DungDonVi"}
      - {type: callable, target: "my_scorers:dung_don_vi", name: dung_don_vi}
      - {type: mlflow, scorer: Correctness, args: {model: "openai:/gpt-4o-mini"}}

Khi `eval.expected_field` là nhiều cột, đáp án của mẫu là dict {khóa: giá trị}:
exact_match / contains so với khóa `expected_key` (mặc định = `output_key`); không đặt
cả hai thì so từng khóa của đáp án với cùng khóa trong output JSON (mọi khóa phải đúng).

Thêm type mới cho cả tiến trình: `ScorerFactory().register("ten_type", LopScorer)`.
"""

from __future__ import annotations

import inspect
import json
import re
import unicodedata
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

from skillops.utils import ObjectImporter, Singleton

if TYPE_CHECKING:
    from skillops.agent import AgentResult
    from skillops.evaluation.dataset import EvalCase


@dataclass(frozen=True)
class Score:
    """Điểm một mẫu. value None: mẫu không chấm được, không tính vào trung bình."""

    WORDS: ClassVar[dict[str, float]] = {
        "yes": 1.0,
        "true": 1.0,
        "pass": 1.0,
        "đúng": 1.0,
        "no": 0.0,
        "false": 0.0,
        "fail": 0.0,
        "sai": 0.0,
    }

    value: float | None
    rationale: str | None = None

    @classmethod
    def of(cls, value: Any) -> Score:
        """Chuẩn hóa kết quả scorer: số, bool, "yes"/"no", Score, Feedback hoặc list."""
        if isinstance(value, Score):
            return value
        if isinstance(value, list):
            return cls._of_list(value)
        if hasattr(value, "value") and hasattr(value, "rationale"):
            return cls._of_feedback(value)
        return cls(cls._number(value))

    @classmethod
    def _of_list(cls, values: list) -> Score:
        """Nhiều Feedback (mlflow): lấy trung bình, gộp các giải thích."""
        scores = [cls.of(v) for v in values]
        nums = [s.value for s in scores if s.value is not None]
        rationale = "; ".join(s.rationale for s in scores if s.rationale) or None
        return cls(sum(nums) / len(nums) if nums else None, rationale)

    @classmethod
    def _of_feedback(cls, feedback: Any) -> Score:
        """mlflow Feedback: lỗi -> không chấm được, ngược lại lấy value, rationale."""
        if getattr(feedback, "error", None):
            return cls(None, f"lỗi: {feedback.error}")
        return cls(cls.of(feedback.value).value, feedback.rationale)

    @classmethod
    def _number(cls, value: Any) -> float | None:
        """None, bool, số, chuỗi ("yes", "0.5") -> số; giá trị khác -> ValueError."""
        if value is None:
            return None
        if isinstance(value, (int, float)):
            return float(value)
        if isinstance(value, str):
            word = value.strip().lower()
            if word in cls.WORDS:
                return cls.WORDS[word]
            try:
                return float(word)
            except ValueError:
                pass
        raise ValueError(f"Scorer trả về giá trị không đổi được thành điểm: {value!r}")


class Scorer(ABC):
    """Lớp cơ sở cho scorer: đặt `name` (tên metric) và cài `score()`."""

    name: str = "score"

    def setup(self, skill_dir: Path) -> None:
        """Gọi một lần trước khi chấm một thư mục skill (vd đọc file schema)."""

    @abstractmethod
    def score(self, result: AgentResult, case: EvalCase) -> Any:
        """Số trong [0, 1], bool, Score, hoặc None nếu mẫu này không chấm được."""

    @staticmethod
    def pick(result: AgentResult, output_key: str | None) -> Any:
        """output[output_key]; không có output_key thì cả câu trả lời (JSON / chữ)."""
        if output_key is None:
            return result.value
        return result.output.get(output_key) if result.output else None

    @staticmethod
    def expected_value(case: EvalCase, key: str | None) -> Any:
        """Đáp án để so: một cột -> case.expected; nhiều cột -> case.expected[key].

        Nhiều cột mà key không có trong đáp án -> ValueError (đặt expected_key).
        """
        if not getattr(case, "multi_expected", False) or key is None:
            return case.expected
        if key not in case.expected:
            raise ValueError(
                f"đáp án không có khóa {key!r} (có: {sorted(case.expected)}); "
                "đặt expected_key của scorer cho đúng tên trong eval.expected_field"
            )
        return case.expected[key]

    @staticmethod
    def normalize(value: Any) -> Any:
        """Chuỗi: NFC, gộp khoảng trắng, chữ thường. Giá trị khác giữ nguyên."""
        if not isinstance(value, str):
            return value
        text = unicodedata.normalize("NFC", value)
        return re.sub(r"\s+", " ", text).strip().lower()

    def __repr__(self) -> str:
        """Tên lớp kèm tên metric."""
        return f"{type(self).__name__}(name={self.name!r})"


class ExactMatch(Scorer):
    """1 nếu output[output_key] (hoặc cả câu trả lời) bằng đáp án.

    expected_field nhiều cột: so output[output_key] với đáp án[expected_key]
    (expected_key mặc định = output_key); không đặt cả hai thì mọi khóa của đáp án
    phải bằng khóa cùng tên trong output JSON.
    """

    def __init__(
        self,
        output_key: str | None = None,
        name: str = "accuracy",
        normalize: bool = False,
        expected_key: str | None = None,
    ):
        """normalize=True: bỏ qua hoa thường, khoảng trắng thừa, dạng Unicode."""
        self.output_key, self.name, self.use_normalize = output_key, name, normalize
        self.expected_key = expected_key

    def score(self, result, case):
        """None khi goldset không có đáp án cho mẫu này."""
        if case.expected is None:
            return None
        key = self.expected_key or self.output_key
        if getattr(case, "multi_expected", False) and key is None:
            return self._match_record(result, case.expected)
        expected = self.expected_value(case, key)
        if expected is None:
            return None
        pred = self.pick(result, self.output_key)
        if isinstance(pred, str) and self.output_key is None:
            pred = pred.strip()
        return self._equal(pred, expected)

    def _equal(self, pred: Any, expected: Any) -> bool:
        """So một giá trị, có normalize nếu bật."""
        if self.use_normalize:
            return self.normalize(pred) == self.normalize(expected)
        return pred == expected

    def _match_record(self, result: AgentResult, expected: dict[str, Any]) -> Score:
        """Mọi khóa có đáp án phải bằng khóa cùng tên trong output JSON."""
        if not isinstance(result.output, dict):
            return Score(0.0, "câu trả lời không phải JSON object")
        wrong = [
            k
            for k, v in expected.items()
            if v is not None and not self._equal(result.output.get(k), v)
        ]
        if wrong:
            return Score(0.0, f"sai khóa: {', '.join(wrong)}")
        return Score(1.0)


class ValidJson(Scorer):
    """1 nếu câu trả lời tách được thành JSON object."""

    def __init__(self, name: str = "valid_json_rate"):
        """name: tên metric."""
        self.name = name

    def score(self, result, case):
        """Đọc cờ valid_json của AgentResult."""
        return result.valid_json


class Contains(Scorer):
    """1 nếu đáp án nằm trong output[output_key] (hoặc cả câu trả lời).

    expected_field nhiều cột: đáp án[expected_key] (mặc định = output_key); không đặt
    cả hai thì mọi giá trị của đáp án phải nằm trong câu trả lời.
    """

    def __init__(
        self,
        output_key: str | None = None,
        name: str = "contains",
        ignore_case: bool = True,
        expected_key: str | None = None,
    ):
        """ignore_case=True: không phân biệt hoa thường."""
        self.output_key, self.name, self.ignore_case = output_key, name, ignore_case
        self.expected_key = expected_key

    def score(self, result, case):
        """None khi goldset không có đáp án cho mẫu này."""
        if case.expected is None:
            return None
        pred = self.pick(result, self.output_key)
        pred = pred if isinstance(pred, str) else json.dumps(pred, ensure_ascii=False)
        key = self.expected_key or self.output_key
        if getattr(case, "multi_expected", False) and key is None:
            wanted = [str(v) for v in case.expected.values() if v is not None]
        else:
            value = self.expected_value(case, key)
            if value is None:
                return None
            wanted = [str(value)]
        if self.ignore_case:
            return all(w.lower() in pred.lower() for w in wanted)
        return all(w in pred for w in wanted)


class JsonSchema(Scorer):
    """1 nếu output JSON đúng schema.

    Kiểm: required, type và enum của các property cấp 1, additionalProperties=false.
    schema: dict, hoặc đường dẫn file; đường dẫn tương đối tính theo thư mục skill
    đang chấm (vd assets/output-schema.json đi kèm skill).
    """

    TYPES: ClassVar[dict[str, tuple[type, ...]]] = {
        "string": (str,),
        "number": (int, float),
        "integer": (int,),
        "boolean": (bool,),
        "object": (dict,),
        "array": (list,),
        "null": (type(None),),
    }

    def __init__(
        self, schema: str | Path | Mapping[str, Any], name: str = "schema_valid"
    ):
        """schema dạng dict dùng ngay; dạng đường dẫn được đọc ở setup()."""
        self.schema_src, self.name = schema, name
        self.schema = schema if isinstance(schema, Mapping) else None

    def setup(self, skill_dir: Path) -> None:
        """Đọc file schema (đường dẫn tương đối tính theo thư mục skill)."""
        if isinstance(self.schema_src, Mapping):
            return
        path = Path(self.schema_src)
        path = path if path.is_absolute() else Path(skill_dir) / path
        if not path.is_file():
            raise FileNotFoundError(f"Scorer {self.name}: không thấy schema {path}")
        self.schema = json.loads(path.read_text(encoding="utf-8"))

    @classmethod
    def type_ok(cls, value: Any, types: Any) -> bool:
        """value có thuộc một trong các kiểu JSON Schema `types` (bool không là số)."""
        names = [types] if isinstance(types, str) else list(types)
        for type_name in names:
            py_types = cls.TYPES.get(type_name)
            bool_as_number = type_name in ("number", "integer") and isinstance(
                value, bool
            )
            if py_types and isinstance(value, py_types) and not bool_as_number:
                return True
        return False

    def score(self, result, case):
        """Score(0, lý do) ở lỗi đầu tiên tìm thấy, Score(1) nếu đúng schema."""
        schema = self.schema
        if schema is None:
            raise RuntimeError(f"Scorer {self.name}: chưa nạp schema (chưa gọi setup)")
        out = result.output
        if out is None:
            return Score(0.0, "không phải JSON object")
        if missing := [k for k in schema.get("required", []) if k not in out]:
            return Score(0.0, f"thiếu {missing}")
        problems = (self.field_problem(schema, k, v) for k, v in out.items())
        problem = next((p for p in problems if p), None)
        return Score(0.0, problem) if problem else Score(1.0)

    @classmethod
    def field_problem(
        cls, schema: Mapping[str, Any], key: str, value: Any
    ) -> str | None:
        """Lỗi của một trường theo schema, None nếu trường hợp lệ."""
        spec = schema.get("properties", {}).get(key)
        if spec is None:
            closed = schema.get("additionalProperties") is False
            return f"thừa trường {key!r}" if closed else None
        if "type" in spec and not cls.type_ok(value, spec["type"]):
            return f"{key!r} sai kiểu, cần {spec['type']}"
        if "enum" in spec and value not in spec["enum"]:
            return f"{key!r} không thuộc enum"
        return None


class CallableScorer(Scorer):
    """Bọc hàm `fn(output, expected, case)`.

    output là dict JSON nếu agent trả JSON, ngược lại là chuỗi trả lời.
    """

    def __init__(self, fn: Callable[..., Any], name: str | None = None):
        """name bỏ trống: lấy tên hàm."""
        self.fn = fn
        self.name = str(name or getattr(fn, "__name__", "custom"))

    def score(self, result, case):
        """Gọi hàm với output, đáp án, mẫu."""
        return self.fn(result.value, case.expected, case)


class MlflowScorer(Scorer):
    """Bọc một scorer của `mlflow.genai.scorers`. Được gọi với:

    inputs={"request": <input>},
    outputs=<output JSON | câu trả lời | output[output_key]>,
    expectations={"expected_response": <đáp án>} (bỏ khi không có đáp án).
    LLM judge (Correctness, Guidelines, ...) cần model/API key theo tài liệu MLflow.
    """

    def __init__(
        self, scorer: Any, name: str | None = None, output_key: str | None = None
    ):
        """name bỏ trống: lấy tên của scorer MLflow."""
        self.scorer = scorer
        default_name = getattr(scorer, "name", None) or type(scorer).__name__
        self.name = str(name or default_name)
        self.output_key = output_key

    def score(self, result, case):
        """Gọi scorer MLflow trực tiếp, không cần trace."""
        outputs = self.pick(result, self.output_key)
        expected = case.expected
        expectations = None if expected is None else {"expected_response": expected}
        return self.scorer(
            inputs={"request": case.inputs}, outputs=outputs, expectations=expectations
        )


class VerdictAccuracy(Scorer):
    """Tỉ lệ tiêu chí có verdict đúng đáp án `{criterionCode: verdict}` của mẫu."""

    def __init__(self, name: str = "verdict_accuracy"):
        """name: tên metric."""
        self.name = name

    def score(self, result, case):
        """Số tiêu chí đúng / số tiêu chí trong đáp án; không có đáp án: None."""
        expected = case.expected
        if isinstance(expected, str):
            expected = json.loads(expected)
        if not isinstance(expected, dict) or not expected:
            return None
        got = (result.output or {}).get("verdicts") or {}
        hits = sum(got.get(code) == verdict for code, verdict in expected.items())
        return hits / len(expected)


class A2AResultValid(Scorer):
    """1 nếu lượt COMPLETED và khe result đúng schema ResultDocument."""

    def __init__(self, name: str = "a2a_result_valid"):
        """name: tên metric."""
        self.name = name

    def score(self, result, case):
        """Đúng hợp đồng hay không."""
        out = result.output or {}
        return out.get("state") == "COMPLETED" and not out.get("schema_errors")


@dataclass(frozen=True)
class VerdictDiff:
    """Hai bộ verdict {mã tiêu chí: verdict} trên cùng tài liệu: `cu` (đáp án, do
    bản skill cũ cho), `moi` (câu trả lời của agent)."""

    cu: dict[str, str]
    moi: dict[str, str]

    def khop(self, codes: frozenset[str] | None = None) -> float:
        """Tỉ lệ verdict giống nhau trên `codes` hoặc mọi tiêu chí của đáp án."""
        ids = [c for c in self.cu if codes is None or c in codes]
        same = sum(self.moi.get(c) == self.cu[c] for c in ids)
        return same / len(ids) if ids else 1.0

    def flipped(
        self,
        codes: frozenset[str],
        opposite: frozenset[str] = frozenset({"pass", "fail"}),
    ) -> list[str]:
        """Tiêu chí trong `codes` bị lật giữa hai verdict của `opposite`
        (pass <-> fail)."""
        return [
            c
            for c in sorted(codes & set(self.cu))
            if {self.cu[c], self.moi.get(c)} == opposite
        ]


class BaselineScorer(Scorer):
    """So `verdicts` trong câu trả lời A2A với đáp án của bản skill cũ.

    Lớp con đặt `diff_cls` (lớp con của VerdictDiff, nếu cần chỉ số riêng) và cài
    `measure`. Mẫu không có đáp án: None; lượt chạy lỗi không có verdict nào nên
    khớp 0.
    """

    diff_cls: ClassVar[type[VerdictDiff]] = VerdictDiff

    def score(self, result: AgentResult, case: EvalCase) -> Any:
        """Score của `measure`, hoặc None nếu mẫu không có đáp án."""
        expected = case.expected
        if isinstance(expected, str):
            expected = json.loads(expected)
        if not expected:
            return None
        verdicts = (result.output or {}).get("verdicts", {})
        return self.measure(self.diff_cls(expected, verdicts))

    @abstractmethod
    def measure(self, so_sanh: Any) -> Score:
        """Điểm của metric trên một cặp verdict (instance của `diff_cls`)."""


class ScorerFactory(metaclass=Singleton):
    """Singleton: dựng scorer từ spec trong config; giữ bảng type -> lớp scorer."""

    DEFAULT_SPECS: ClassVar[tuple[str, ...]] = ("valid_json", "exact_match")
    RESERVED: ClassVar[tuple[str, ...]] = ("custom", "callable", "mlflow")

    def __init__(self) -> None:
        """Bảng type ban đầu gồm các scorer built-in."""
        self.types: dict[str, type[Scorer]] = {
            "exact_match": ExactMatch,
            "valid_json": ValidJson,
            "contains": Contains,
            "json_schema": JsonSchema,
            "verdict_accuracy": VerdictAccuracy,
            "a2a_result_valid": A2AResultValid,
        }

    def register(self, type_name: str, scorer_cls: type[Scorer]) -> None:
        """Thêm type mới cho YAML: {type: <type_name>, ...tham số __init__}."""
        if type_name in self.RESERVED:
            raise ValueError(f"Tên type {type_name!r} đã dành riêng: {self.RESERVED}")
        if not (isinstance(scorer_cls, type) and issubclass(scorer_cls, Scorer)):
            raise TypeError(f"{scorer_cls!r} phải là lớp kế thừa Scorer")
        self.types[type_name] = scorer_cls

    def build(self, spec: Any, base_dir: str | Path | None = None) -> Scorer:
        """Spec (chuỗi, dict, Scorer, hàm, scorer MLflow) -> Scorer."""
        base = Path(base_dir) if base_dir else None
        if isinstance(spec, Scorer):
            return spec
        if isinstance(spec, str):
            spec = {"type": spec}
        if isinstance(spec, Mapping):
            return self._from_spec(dict(spec), base)
        if self.is_mlflow_scorer(spec):
            return MlflowScorer(spec)
        if callable(spec):
            return CallableScorer(spec)
        raise ValueError(f"Không dựng được scorer từ {spec!r}")

    def build_all(
        self, specs: Sequence[Any] | None, base_dir: str | Path | None = None
    ) -> list[Scorer]:
        """Dựng các scorer; bỏ trống: valid_json + exact_match; tên trùng -> lỗi."""
        scorers = [self.build(s, base_dir) for s in (specs or self.DEFAULT_SPECS)]
        names = [s.name for s in scorers]
        if dupes := sorted({n for n in names if names.count(n) > 1}):
            raise ValueError(f"Tên scorer bị trùng: {dupes}; đặt `name` khác nhau")
        if "latency_p50_ms" in names:
            raise ValueError("latency_p50_ms là metric có sẵn, không đặt trùng tên")
        return scorers

    @staticmethod
    def is_mlflow_scorer(obj: Any) -> bool:
        """obj có phải scorer của mlflow.genai (instance mlflow Scorer) không."""
        if not type(obj).__module__.startswith("mlflow"):
            return False
        from mlflow.genai.scorers import Scorer as MlflowBase

        return isinstance(obj, MlflowBase)

    # ---------- nội bộ ----------
    def _from_spec(self, spec: dict[str, Any], base_dir: Path | None) -> Scorer:
        """Dispatch theo `type` của spec."""
        kind = spec.pop("type", None)
        builders = {
            "custom": self._custom,
            "callable": self._callable,
            "mlflow": self._mlflow,
        }
        if kind in builders:
            return builders[kind](spec, base_dir)
        if kind in self.types:
            return self._registered(kind, spec)
        supported = sorted([*self.types, *self.RESERVED])
        raise ValueError(
            f"Scorer type {kind!r} không hỗ trợ; dùng một trong {supported}"
        )

    def _registered(self, kind: str, spec: dict[str, Any]) -> Scorer:
        """Scorer built-in / đã register: khóa của spec phải khớp tham số __init__."""
        cls = self.types[kind]
        allowed = set(inspect.signature(cls.__init__).parameters) - {"self"}
        if unknown := sorted(set(spec) - allowed):
            raise ValueError(
                f"Scorer {kind}: khóa không hỗ trợ {unknown} "
                f"(hỗ trợ: {sorted(allowed)})"
            )
        return cls(**spec)

    @staticmethod
    def _target(spec: dict[str, Any], base_dir: Path | None, kind: str) -> Any:
        """Nạp đối tượng ở spec["target"] ("module:attr")."""
        if not spec.get("target"):
            raise ValueError(f"Scorer {kind} cần `target: module:attr`")
        return ObjectImporter().load(spec["target"], base_dir)

    def _custom(self, spec: dict[str, Any], base_dir: Path | None) -> Scorer:
        """Lớp kế thừa Scorer (khởi tạo với spec["args"]) hoặc instance Scorer."""
        obj = self._target(spec, base_dir, "custom")
        if isinstance(obj, type) and issubclass(obj, Scorer):
            scorer = obj(**(spec.get("args") or {}))
        elif isinstance(obj, Scorer):
            scorer = obj
        else:
            raise TypeError(f"Scorer custom: {spec['target']} phải kế thừa Scorer")
        if spec.get("name"):
            scorer.name = str(spec["name"])
        return scorer

    def _callable(self, spec: dict[str, Any], base_dir: Path | None) -> Scorer:
        """Hàm Python fn(output, expected, case), hoặc hàm gắn @scorer của MLflow."""
        fn = self._target(spec, base_dir, "callable")
        if self.is_mlflow_scorer(fn):
            return MlflowScorer(fn, spec.get("name"), spec.get("output_key"))
        if not callable(fn):
            raise ValueError(f"Scorer callable: {spec['target']} không gọi được")
        return CallableScorer(fn, spec.get("name"))

    def _mlflow(self, spec: dict[str, Any], base_dir: Path | None) -> Scorer:
        """Scorer built-in của mlflow.genai.scorers theo tên, hoặc nạp từ target."""
        if spec.get("target"):
            obj = self._target(spec, base_dir, "mlflow")
        elif spec.get("scorer"):
            import mlflow.genai.scorers as mlflow_scorers

            obj = getattr(mlflow_scorers, spec["scorer"], None)
            if obj is None:
                raise ValueError(
                    f"mlflow.genai.scorers không có scorer {spec['scorer']!r}"
                )
        else:
            raise ValueError("Scorer mlflow cần `scorer: <tên built-in>` hoặc `target`")
        obj = obj(**(spec.get("args") or {})) if isinstance(obj, type) else obj
        return MlflowScorer(obj, spec.get("name"), spec.get("output_key"))
