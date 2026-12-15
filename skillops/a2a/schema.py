"""Kiểm tài liệu theo schema của hợp đồng (`contract/a2a.schema.json`, kèm trong gói).

    ContractSchema().errors("ResultDocument", doc)   # [] nếu hợp lệ
    ContractSchema().check("AgentCard", card)        # ContractError nếu sai

Tên gốc hợp lệ: các khoá trong `$defs` của bundle (AgentCard, RunCommand,
ResultDocument, ErrorDocument, StatusUpdateEvent, JsonRpcRequest, ...).
"""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path
from typing import Any

from skillops.utils import Singleton

BUNDLE = Path(__file__).resolve().parent / "contract" / "a2a.schema.json"
MAX_ERRORS = 10


class ContractError(ValueError):
    """Tài liệu không đúng schema của hợp đồng."""


class ContractSchema(metaclass=Singleton):
    """Singleton: bundle schema nạp một lần, validator dựng trễ theo từng gốc."""

    def __init__(self, bundle: Path = BUNDLE) -> None:
        """bundle: đường dẫn a2a.schema.json (mặc định bản kèm trong gói)."""
        self.bundle: dict[str, Any] = json.loads(bundle.read_text(encoding="utf-8"))

    @property
    def roots(self) -> list[str]:
        """Các gốc kiểm được (`$defs`)."""
        return sorted(self.bundle.get("$defs", {}))

    def errors(self, root: str, doc: Any) -> list[str]:
        """Danh sách lỗi (tối đa MAX_ERRORS), dạng `đường/dẫn: thông điệp`.

        Lỗi của `contains` / `anyOf` / `oneOf` được thay bằng các lỗi con sâu nhất,
        để chỉ đúng trường sai thay vì cả mảng.
        """
        validator = self._validator(root)
        out: list[str] = []
        for top in validator.iter_errors(doc):
            for err in self._leaves(top):
                where = "/".join(str(p) for p in err.absolute_path) or "(gốc)"
                out.append(f"{where}: {err.message[:200]}")
                if len(out) >= MAX_ERRORS:
                    return out
        return out

    @classmethod
    def _leaves(cls, err: Any) -> list[Any]:
        """Lỗi con sâu nhất của một lỗi (chính nó nếu không có lỗi con)."""
        if not err.context:
            return [err]
        return [leaf for sub in err.context for leaf in cls._leaves(sub)]

    def check(self, root: str, doc: Any) -> None:
        """ContractError nếu `doc` không đúng `$defs/<root>`."""
        if errs := self.errors(root, doc):
            raise ContractError(f"{root} sai hợp đồng: " + "; ".join(errs))

    def _validator(self, root: str) -> Any:
        """Validator Draft 2020-12 cho một gốc (cache theo gốc)."""
        if root not in self.bundle.get("$defs", {}):
            raise KeyError(f"Schema hợp đồng không có $defs/{root}")
        return _build_validator(json.dumps(self.bundle), root)


@cache
def _build_validator(bundle_json: str, root: str) -> Any:
    """Dựng validator (jsonschema nạp trễ: chỉ cần khi kiểm)."""
    from jsonschema import Draft202012Validator

    bundle = json.loads(bundle_json)
    return Draft202012Validator({**bundle, "$ref": f"#/$defs/{root}"})
