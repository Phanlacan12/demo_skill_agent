"""Nạp đối tượng Python từ chuỗi "module:attr".

Dùng cho scorer tự viết và lớp API tùy biến khai báo trong config.
"""

import importlib
import sys
from pathlib import Path
from typing import Any

from skillops.utils.singleton import Singleton


class ObjectImporter(metaclass=Singleton):
    """Singleton: nạp đối tượng từ "pkg.module:attr", nhớ thư mục đã thêm sys.path."""

    def __init__(self) -> None:
        """Chưa thêm thư mục nào vào sys.path."""
        self.search_paths: list[str] = []

    def add_path(self, base_dir: str | Path) -> None:
        """Thêm thư mục (thường chứa file config) vào sys.path.

        Nhờ đó import được module nằm cạnh file config.
        """
        path = str(Path(base_dir).resolve())
        if path not in sys.path:
            sys.path.insert(0, path)
        if path not in self.search_paths:
            self.search_paths.append(path)

    def load(self, target: str, base_dir: str | Path | None = None) -> Any:
        """Chuỗi "pkg.module:attr" -> đối tượng.

        Vd `scorers:MyScorer` cho file scorers.py nằm cạnh skillops.yaml.
        """
        module_name, sep, attr = target.partition(":")
        if not sep or not module_name or not attr:
            raise ValueError(f"{target!r} không đúng dạng 'module:attr'")
        if base_dir is not None:
            self.add_path(base_dir)
        obj: Any = importlib.import_module(module_name)
        for part in attr.split("."):
            try:
                obj = getattr(obj, part)
            except AttributeError as e:
                raise ValueError(
                    f"Không tìm thấy {attr!r} trong module {module_name!r}"
                ) from e
        return obj
