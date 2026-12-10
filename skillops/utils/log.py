"""Chuẩn log của hệ thống.

Quy ước (chi tiết ở README, mục "Chuẩn log"):

- Lấy logger bằng `get_logger(__name__)`, không dùng `print` hay `logging.getLogger` trực tiếp.
- Mỗi dòng log là một **sự kiện**: `log.info("<miền>.<hành động>[.<kết quả>]", "<mô tả tiếng Việt>", khóa=giá_trị, ...)`.
  Tên sự kiện viết thường, không dấu, nối bằng dấu chấm; tên trường viết snake_case.
- Mức log: DEBUG chi tiết để gỡ lỗi; INFO mốc nghiệp vụ; WARNING bất thường nhưng vẫn chạy tiếp;
  ERROR thao tác thất bại (dùng `log.exception` trong khối `except` để kèm traceback).
- Trường chung gắn tự động cho mọi dòng trong một phạm vi: `with bind_context(request_id=...):`.
- Đo thời gian: `with log_duration(log, "skill.pull", version=7):` sinh `skill.pull` (kèm `duration_ms`)
  hoặc `skill.pull.failed` nếu có lỗi.
- Log ra stderr; stdout của CLI chỉ dành cho kết quả lệnh. Định dạng chọn bằng LOG_FORMAT=text|json,
  mức bằng LOG_LEVEL. Trường có tên chứa password/secret/token/api_key/access_key/authorization bị che.
"""
from __future__ import annotations

import contextvars
import json
import logging
import os
import sys
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

_CONTEXT: contextvars.ContextVar[dict[str, Any]] = contextvars.ContextVar("log_context", default={})
_SENSITIVE = ("password", "secret", "token", "api_key", "access_key", "authorization")
_NOISY_LIBS = ("mlflow", "urllib3", "botocore", "boto3", "s3transfer", "httpx", "httpcore", "alembic",
               "langchain", "langchain_core", "langgraph", "git", "asyncio", "multipart")
_configured = False


# ---------- định dạng ----------
def _redact(fields: dict[str, Any]) -> dict[str, Any]:
    """Che trường nhạy cảm, bỏ trường rỗng (None)."""
    return {k: "***" if any(s in k.lower() for s in _SENSITIVE) else v for k, v in fields.items() if v is not None}


def _fmt_value(v: Any) -> str:
    """Chuỗi có khoảng trắng hoặc ký tự đặc biệt được đặt trong ngoặc kép; giá trị khác in dạng JSON gọn."""
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False) if (not v or any(c in v for c in ' "=|\n')) else v
    if isinstance(v, float):
        v = round(v, 4)
    return json.dumps(v, ensure_ascii=False, default=str, separators=(",", ":"))


class _ContextFilter(logging.Filter):
    """Gắn context (bind_context) và giá trị mặc định cho log từ thư viện ngoài."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.ctx = _CONTEXT.get()
        record.event = getattr(record, "event", None)
        record.fields = getattr(record, "fields", {})
        return True


def _timestamp(record: logging.LogRecord) -> str:
    return datetime.fromtimestamp(record.created).astimezone().isoformat(timespec="milliseconds")


class TextFormatter(logging.Formatter):
    """<thời gian> <MỨC> <logger> <sự kiện> k=v ... | <mô tả>"""

    def format(self, record: logging.LogRecord) -> str:
        fields = _redact({**record.ctx, **record.fields})
        kv = " ".join(f"{k}={_fmt_value(v)}" for k, v in fields.items())
        line = f"{_timestamp(record)} {record.levelname:<7} {record.name} {record.event or '-'}"
        line += f" {kv}" if kv else ""
        msg = record.getMessage()
        line += f" | {msg}" if msg else ""
        if record.exc_info:
            line += "\n" + self.formatException(record.exc_info)
        return line


class JsonFormatter(logging.Formatter):
    """Mỗi dòng một JSON, dành cho hệ thống gom log."""

    def format(self, record: logging.LogRecord) -> str:
        data = {"ts": _timestamp(record), "level": record.levelname, "logger": record.name,
                "event": record.event, "message": record.getMessage(),
                **_redact({**record.ctx, **record.fields})}
        if record.exc_info:
            data["exc"] = self.formatException(record.exc_info)
        return json.dumps(data, ensure_ascii=False, default=str)


def _make_handler(stream_or_path: Any, fmt: str) -> logging.Handler:
    handler = (logging.FileHandler(stream_or_path, encoding="utf-8") if isinstance(stream_or_path, (str, Path))
               else logging.StreamHandler(stream_or_path))
    handler.addFilter(_ContextFilter())
    handler.setFormatter(JsonFormatter() if fmt == "json" else TextFormatter())
    return handler


# ---------- cấu hình ----------
def setup_logging(level: str | None = None, fmt: str | None = None) -> None:
    """Cấu hình log cho cả tiến trình; gọi một lần ở điểm vào (CLI, API). Gọi lại không có tác dụng."""
    global _configured
    if _configured:
        return
    level = (level or os.getenv("LOG_LEVEL", "INFO")).upper()
    fmt = (fmt or os.getenv("LOG_FORMAT", "text")).lower()
    root = logging.getLogger()
    root.handlers[:] = [_make_handler(sys.stderr, fmt)]
    root.setLevel(level)
    for name in _NOISY_LIBS:  # thư viện ngoài: chỉ hiện từ WARNING, đi qua cùng định dạng của hệ thống
        lib = logging.getLogger(name)
        lib.handlers[:] = []  # mlflow tự gắn handler riêng và tắt propagate
        lib.propagate = True
        lib.setLevel(max(logging.WARNING, logging.getLevelName(level)))
    logging.captureWarnings(True)
    _configured = True


# ---------- logger ----------
class StructLogger:
    """Logger theo chuẩn sự kiện: log.info("eval.done", "Chấm xong", accuracy=1.0)."""

    def __init__(self, name: str):
        self._logger = logging.getLogger(name)

    def _emit(self, level: int, event: str, message: str, exc_info: bool, fields: dict[str, Any]) -> None:
        if self._logger.isEnabledFor(level):
            self._logger.log(level, message, exc_info=exc_info, stacklevel=3,
                             extra={"event": event, "fields": fields})

    def debug(self, event: str, message: str = "", **fields: Any) -> None:
        self._emit(logging.DEBUG, event, message, False, fields)

    def info(self, event: str, message: str = "", **fields: Any) -> None:
        self._emit(logging.INFO, event, message, False, fields)

    def warning(self, event: str, message: str = "", **fields: Any) -> None:
        self._emit(logging.WARNING, event, message, False, fields)

    def error(self, event: str, message: str = "", **fields: Any) -> None:
        self._emit(logging.ERROR, event, message, False, fields)

    def exception(self, event: str, message: str = "", **fields: Any) -> None:
        """Dùng trong khối except: mức ERROR, kèm traceback."""
        self._emit(logging.ERROR, event, message, True, fields)

    def is_debug(self) -> bool:
        return self._logger.isEnabledFor(logging.DEBUG)


_loggers: dict[str, StructLogger] = {}


def get_logger(name: str) -> StructLogger:
    if name not in _loggers:
        _loggers[name] = StructLogger(name)
    return _loggers[name]


# ---------- tiện ích ----------
@contextmanager
def bind_context(**fields: Any) -> Iterator[None]:
    """Gắn các trường cho mọi dòng log bên trong khối (kể cả log của hàm được gọi)."""
    token = _CONTEXT.set({**_CONTEXT.get(), **fields})
    try:
        yield
    finally:
        _CONTEXT.reset(token)


@contextmanager
def log_duration(log: StructLogger, event: str, message: str = "", *, level: str = "info",
                 **fields: Any) -> Iterator[dict[str, Any]]:
    """Đo thời gian một khối. Trả về dict để bổ sung trường trong khối: `with log_duration(...) as f: f["x"] = 1`."""
    extra: dict[str, Any] = {}
    t0 = time.perf_counter()
    try:
        yield extra
    except Exception:
        log.exception(f"{event}.failed", message, duration_ms=round((time.perf_counter() - t0) * 1000, 1),
                      **fields, **extra)
        raise
    getattr(log, level)(event, message, duration_ms=round((time.perf_counter() - t0) * 1000, 1), **fields, **extra)


@contextmanager
def capture_logs(path: str | Path, fmt: str = "text") -> Iterator[Path]:
    """Ghi thêm mọi log trong khối ra file (ví dụ để đính kèm vào run MLflow)."""
    path = Path(path)
    handler = _make_handler(path, fmt)
    handler.setLevel(logging.DEBUG)
    root = logging.getLogger()
    root.addHandler(handler)
    try:
        yield path
    finally:
        root.removeHandler(handler)
        handler.close()


def preview(text: str, limit: int = 80) -> str:
    """Rút gọn văn bản người dùng trước khi log (chỉ dùng ở mức DEBUG)."""
    return text if len(text) <= limit else text[: limit - 1] + "…"
