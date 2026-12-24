"""Chuẩn hoá câu trả lời của AI theo schema: chạy được với MỌI model BE chọn.

Structured output (json_schema / tool use) không bảo đảm câu trả lời đủ trường: model nhỏ
(vd Haiku) hay bỏ trường bắt buộc, trả số dưới dạng chuỗi, trả enum lạ, trả object thay vì
mảng. Code đối soát đọc thẳng các trường đó (s["section"], e["line_start"]...) nên chỉ một
câu trả lời lệch là hỏng cả lượt (lượt ILIS 24 phút sập ở bước ghi Excel: KeyError 'section').

`conform(data, schema)` ép câu trả lời về đúng khuôn của schema TRƯỚC khi tới code xử lý:
- thiếu trường bắt buộc -> giá trị rỗng theo kiểu ("" / 0 / False / [] / {});
- sai kiểu -> đổi kiểu nếu được ("12" -> 12, "a" -> ["a"]), không thì giá trị rỗng;
- enum lạ -> khớp không phân biệt hoa thường / dấu, không khớp được -> "" (code coi như
  "Chưa chấm", không bao giờ tự nâng thành "Khớp");
- phần tử mảng không đúng kiểu object -> bỏ.

`json_from_text` đọc JSON trong câu trả lời dạng chữ (model không hỗ trợ structured output).
`srs_key` chuẩn hoá mã yêu cầu model trả về ("s199", " S-199 " -> "S-199").
"""

from __future__ import annotations

import json
import re
import unicodedata
from typing import Any

EMPTY = {
    "string": "",
    "integer": 0,
    "number": 0,
    "boolean": False,
    "array": [],
    "object": {},
}
SRS_ID = re.compile(r"^\s*([A-Za-z]+)\s*[-_ ]?\s*0*(\d+)\s*$")


def fold(text: str) -> str:
    """Chuỗi để so enum: bỏ dấu, hoa thường, khoảng trắng thừa."""
    raw = unicodedata.normalize("NFD", str(text)).replace("đ", "d").replace("Đ", "D")
    plain = "".join(c for c in raw if unicodedata.category(c) != "Mn")
    return " ".join(plain.lower().split())


def empty(schema: dict[str, Any]) -> Any:
    """Giá trị rỗng của một schema (object: đủ trường bắt buộc, đệ quy)."""
    kind = schema.get("type")
    if kind == "object":
        props = schema.get("properties") or {}
        return {k: empty(props.get(k) or {}) for k in schema.get("required") or []}
    return list(EMPTY[kind]) if kind == "array" else EMPTY.get(str(kind), "")


def _enum(value: Any, allowed: list[Any]) -> Any:
    """Giá trị enum hợp lệ gần nhất; không khớp -> "" (không đoán)."""
    if value in allowed:
        return value
    key = fold(value) if isinstance(value, str) else None
    for a in allowed:
        if isinstance(a, str) and key is not None and fold(a) == key:
            return a
    return ""


def _number(value: Any, integer: bool) -> Any:
    """Số từ int / float / chuỗi ("12", "12.0", "dòng 12"); không đọc được -> 0."""
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        return int(value) if integer else value
    m = re.search(r"-?\d+(?:\.\d+)?", str(value or ""))
    if not m:
        return 0
    return int(float(m.group())) if integer else float(m.group())


def conform(data: Any, schema: dict[str, Any]) -> Any:
    """`data` ép về đúng khuôn của `schema` (JSON Schema con: object / array / enum / kiểu)."""
    kind = schema.get("type")
    if kind == "object":
        if not isinstance(data, dict):
            return empty(schema)
        props = schema.get("properties") or {}
        out = dict(data)
        for key, sub in props.items():
            if key in out:
                out[key] = conform(out[key], sub)
        for key in schema.get("required") or []:
            if key not in out or out[key] is None:
                out[key] = empty(props.get(key) or {})
        return out
    if kind == "array":
        if data is None:
            return []
        sub = schema.get("items") or {}
        if isinstance(data, str) and sub.get("type") == "string":
            # "a, b; c" thay vì ["a", "b", "c"]
            data = [p.strip() for p in re.split(r"[,;\n]", data) if p.strip()]
        items = data if isinstance(data, list) else [data]
        if sub.get("type") == "object":
            items = [i for i in items if isinstance(i, dict)]
        return [conform(i, sub) for i in items]
    if kind in ("integer", "number"):
        return _number(data, kind == "integer")
    if kind == "boolean":
        if isinstance(data, bool):
            return data
        return str(data).strip().lower() in ("true", "1", "yes", "có")
    if kind == "string":
        if data is None:
            text = ""
        elif isinstance(data, str):
            text = data
        elif isinstance(data, (dict, list)):
            text = json.dumps(data, ensure_ascii=False)
        else:
            text = str(data)
        return _enum(text, schema["enum"]) if schema.get("enum") else text
    return data


def json_from_text(text: str) -> Any:
    """Đối tượng JSON đầu tiên trong câu trả lời dạng chữ (có thể nằm trong ```json ...```)."""
    text = str(text or "")
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    if fenced:
        try:
            return json.loads(fenced.group(1))
        except ValueError:
            pass
    start = text.find("{")
    while start != -1:
        try:
            obj, _ = json.JSONDecoder().raw_decode(text[start:])
            return obj
        except ValueError:
            start = text.find("{", start + 1)
    raise ValueError("câu trả lời không có JSON")


def srs_key(value: Any) -> str:
    """Mã yêu cầu model trả về -> dạng chuẩn "S-001" ("s1", "S 001", " S-001 ")."""
    text = str(value or "").strip()
    m = SRS_ID.match(text)
    return f"{m.group(1).upper()}-{int(m.group(2)):03d}" if m else text


def as_text(value: Any) -> str:
    """Chuỗi hiển thị an toàn (None -> "")."""
    return "" if value is None else str(value)
