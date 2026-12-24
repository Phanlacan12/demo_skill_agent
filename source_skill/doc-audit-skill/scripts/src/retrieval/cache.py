"""Cache JSON trên đĩa theo khoá nội dung (hash). Ghi nguyên tử để các luồng song song
không đọc file dở."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path

from src.config import get_settings


def content_key(*parts) -> str:
    raw = json.dumps(parts, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


class JsonCache:
    def __init__(self, namespace: str, root: Path | None = None):
        self.dir = (root or get_settings().cache_dir) / namespace

    def _path(self, key: str) -> Path:
        return self.dir / key[:2] / f"{key}.json"

    def get(self, key: str) -> dict | None:
        try:
            return json.loads(self._path(key).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def put(self, key: str, value: dict) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(value, f, ensure_ascii=False)
        os.replace(tmp, path)
