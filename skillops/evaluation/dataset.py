"""Goldset: tập câu hỏi có đáp án để chấm skill (.jsonl, .json, .csv, .parquet)."""

import csv
import hashlib
import json
import math
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from skillops.utils import Singleton


@dataclass(frozen=True)
class EvalCase:
    """Một mẫu của goldset. `row` giữ cả dòng để scorer tự viết dùng thêm cột khác."""

    inputs: str
    expected: Any = None
    row: dict[str, Any] = field(default_factory=dict)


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
        input_field: str = "text",
        expected_field: str | None = "label",
    ) -> list[EvalCase]:
        """Thiếu cột input (hoặc cột expected khi đã cấu hình) -> ValueError."""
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

    # ---------- nội bộ ----------
    @classmethod
    def _case(
        cls,
        path: Path,
        index: int,
        row: Any,
        input_field: str,
        expected_field: str | None,
    ) -> EvalCase:
        """Một dòng goldset -> EvalCase; thiếu cột input / expected -> lỗi."""
        if not isinstance(row, dict) or cls._missing(row.get(input_field)):
            raise ValueError(f"{path}: dòng {index} thiếu cột input {input_field!r}")
        if expected_field and expected_field not in row:
            raise ValueError(
                f"{path}: dòng {index} thiếu cột expected {expected_field!r}"
            )
        expected = row.get(expected_field) if expected_field else None
        expected = None if cls._missing(expected) else expected
        return EvalCase(str(row[input_field]), expected, dict(row))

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
