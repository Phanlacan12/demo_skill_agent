"""Goldset: tập câu hỏi có đáp án để chấm skill (.jsonl, .json, .csv, .parquet).

Cột đưa cho agent (`input_field`) và cột đáp án (`expected_field`) là một tên cột
hoặc nhiều cột:

- input_field: "text" -> agent nhận nguyên giá trị cột text;
  [tieu_de, noi_dung] -> agent nhận một JSON object {"tieu_de": .., "noi_dung": ..}.
- expected_field: "label" -> đáp án là giá trị cột label;
  [don_vi, do_khan] -> đáp án là dict {"don_vi": .., "do_khan": ..};
  {don_vi: label, do_khan: muc_khan} -> dict theo khóa đầu ra của skill, giá trị lấy
  từ cột tương ứng (khi tên cột goldset khác tên trường đầu ra);
  None -> goldset không có đáp án.
"""

import csv
import hashlib
import json
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeAlias

from skillops.utils import Singleton

InputFields: TypeAlias = str | Sequence[str]
ExpectedFields: TypeAlias = str | Sequence[str] | Mapping[str, str] | None


@dataclass(frozen=True)
class EvalCase:
    """Một mẫu của goldset. `row` giữ cả dòng để scorer tự viết dùng thêm cột khác.

    multi_expected: expected_field nhiều cột, `expected` là dict {khóa: đáp án}
    (khóa không có đáp án ở mẫu này mang giá trị None).
    """

    inputs: str
    expected: Any = None
    row: dict[str, Any] = field(default_factory=dict)
    multi_expected: bool = False


class GoldsetLoader(metaclass=Singleton):
    """Singleton: đọc goldset thành list EvalCase, tính digest file goldset."""

    def __init__(self) -> None:
        """Bảng hàm đọc theo đuôi file."""
        self.readers: dict[str, Callable[[Path], list[dict[str, Any]]]] = {
            ".jsonl": self._read_jsonl,
            ".json": self._read_json,
            ".csv": self._read_csv,
            ".parquet": self._read_parquet,
        }

    def load(
        self,
        path: str | Path,
        input_field: InputFields = "text",
        expected_field: ExpectedFields = "label",
    ) -> list[EvalCase]:
        """Thiếu cột input (hoặc cột expected khi đã cấu hình) -> ValueError."""
        self.input_columns(input_field)
        self.expected_columns(expected_field)
        path = Path(path)
        if not path.is_file():
            raise FileNotFoundError(f"Không thấy goldset {path}")
        rows = self.read_rows(path)
        if not rows:
            raise ValueError(f"{path}: goldset rỗng")
        return [
            self._case(path, i, row, input_field, expected_field)
            for i, row in enumerate(rows, 1)
        ]

    def read_rows(self, path: Path) -> list[dict[str, Any]]:
        """Đọc file goldset thành list dict theo đuôi file."""
        reader = self.readers.get(path.suffix.lower())
        if reader is None:
            raise ValueError(
                f"{path}: không hỗ trợ định dạng {path.suffix or '(không đuôi)'}; "
                f"dùng {', '.join(self.readers)}"
            )
        return reader(path)

    @staticmethod
    def digest(path: str | Path) -> str:
        """sha256 của file goldset, ghi vào run để biết đã chấm trên bộ dữ liệu nào."""
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()

    # ---------- cột input / expected ----------
    @staticmethod
    def input_columns(spec: InputFields) -> list[str]:
        """input_field -> danh sách tên cột; rỗng, sai kiểu -> ValueError."""
        cols = [spec] if isinstance(spec, str) else list(spec or ())
        if not cols or not all(isinstance(c, str) and c for c in cols):
            raise ValueError(
                f"input_field phải là tên cột hoặc danh sách tên cột, nhận {spec!r}"
            )
        return cols

    @staticmethod
    def expected_columns(spec: ExpectedFields) -> dict[str, str] | None:
        """expected_field -> {khóa đáp án: tên cột}; một cột hoặc None -> None."""
        if spec is None or isinstance(spec, str):
            return None
        cols = dict(spec) if isinstance(spec, Mapping) else {c: c for c in spec}
        if not cols or not all(
            isinstance(k, str) and k and isinstance(v, str) and v
            for k, v in cols.items()
        ):
            raise ValueError(
                "expected_field phải là tên cột, danh sách tên cột hoặc mapping "
                f"{{khóa: tên cột}}, nhận {spec!r}"
            )
        return cols

    @classmethod
    def compose_input(cls, row: Mapping[str, Any], spec: InputFields) -> str:
        """Văn bản đưa cho agent: một cột -> giá trị cột; nhiều cột -> JSON object.

        Ô kiểu dict / list (vd lệnh mẫu của eval.mode=a2a) thành JSON.
        """
        if isinstance(spec, str):
            value = row[spec]
            if isinstance(value, (dict, list)):
                return json.dumps(value, ensure_ascii=False, default=str)
            return str(value)
        data = {c: None if cls._missing(row.get(c)) else row.get(c) for c in spec}
        return json.dumps(data, ensure_ascii=False, default=str)

    @staticmethod
    def field_param(spec: InputFields | ExpectedFields) -> str:
        """Giá trị ghi vào param MLflow: một cột giữ nguyên tên, nhiều cột -> JSON."""
        if spec is None or isinstance(spec, str):
            return str(spec)
        if isinstance(spec, Mapping):
            return json.dumps(dict(spec), ensure_ascii=False)
        return json.dumps(list(spec), ensure_ascii=False)

    @staticmethod
    def parse_field_param(raw: str) -> InputFields | ExpectedFields:
        """Ngược của field_param (đọc param eval_input_field của run eval)."""
        text = raw.strip()
        if text.startswith(("[", "{")):
            return json.loads(text)
        return None if text == "None" else text

    # ---------- nội bộ ----------
    @classmethod
    def _case(
        cls,
        path: Path,
        index: int,
        row: Any,
        input_field: InputFields,
        expected_field: ExpectedFields,
    ) -> EvalCase:
        """Một dòng goldset -> EvalCase; thiếu cột input / expected -> lỗi."""
        if not isinstance(row, dict):
            raise ValueError(f"{path}: dòng {index} không phải object")
        for col in cls.input_columns(input_field):
            if cls._missing(row.get(col)):
                raise ValueError(f"{path}: dòng {index} thiếu cột input {col!r}")
        inputs = cls.compose_input(row, input_field)
        multi = cls.expected_columns(expected_field)
        if multi is not None:
            expected: Any = {}
            for key, col in multi.items():
                if col not in row:
                    raise ValueError(f"{path}: dòng {index} thiếu cột expected {col!r}")
                expected[key] = None if cls._missing(row[col]) else row[col]
            if all(v is None for v in expected.values()):
                expected = None
            return EvalCase(inputs, expected, dict(row), multi_expected=True)
        if expected_field and expected_field not in row:
            raise ValueError(
                f"{path}: dòng {index} thiếu cột expected {expected_field!r}"
            )
        expected = row.get(expected_field) if expected_field else None
        expected = None if cls._missing(expected) else expected
        return EvalCase(inputs, expected, dict(row))

    @staticmethod
    def _missing(value: Any) -> bool:
        """Ô trống: None hoặc NaN (pandas)."""
        return value is None or (isinstance(value, float) and math.isnan(value))

    @staticmethod
    def _read_jsonl(path: Path) -> list[dict[str, Any]]:
        """Mỗi dòng một JSON object, bỏ dòng trống."""
        lines = path.read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines if line.strip()]

    @staticmethod
    def _read_json(path: Path) -> list[dict[str, Any]]:
        """Một mảng JSON object."""
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, list):
            raise ValueError(f"{path}: file .json của goldset phải là một mảng object")
        return data

    @staticmethod
    def _read_csv(path: Path) -> list[dict[str, Any]]:
        """CSV có dòng tiêu đề; mọi giá trị là chuỗi."""
        with path.open(encoding="utf-8", newline="") as f:
            return list(csv.DictReader(f))

    @staticmethod
    def _read_parquet(path: Path) -> list[dict[str, Any]]:
        """Parquet đọc bằng pandas."""
        import pandas as pd

        return pd.read_parquet(path).to_dict("records")
