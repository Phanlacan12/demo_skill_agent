"""Chuẩn log của hệ thống.

Quy ước (chi tiết ở README, mục "Chuẩn log"):

- Lấy logger bằng `get_logger(__name__)`, không dùng `print` hay `logging.getLogger` trực tiếp.
- Mỗi dòng log là một **sự kiện**:
  `log.info("<miền>.<hành động>[.<kết quả>]", "<mô tả tiếng Việt>", khóa=giá_trị, ...)`.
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
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from types import MappingProxyType
from typing import Any

# mặc định bất biến: bind_context luôn tạo dict mới, không ai được sửa giá trị dùng chung
_CONTEXT: contextvars.ContextVar[Mapping[str, Any]] = contextvars.ContextVar(
    "log_context", default=MappingProxyType({})
)
_SENSITIVE = ("password", "secret", "token", "api_key", "access_key", "authorization")
_NOISY_LIBS = (
    "mlflow",
    "urllib3",
    "botocore",
    "boto3",
    "s3transfer",
    "httpx",
    "httpcore",
    "httpx2",  # anthropic / starlette ≥ bản 2026 dùng httpx2: INFO ghi URL từng request (vd URL ký sẵn)
    "httpcore2",
    "alembic",
    "langchain",
    "langchain_core",
    "langchain_anthropic",
    "langgraph",
    "deepagents",
    "anthropic",  # DEBUG của SDK ghi cả thân request (văn bản gửi AI): không bao giờ để lọt vào log
    "git",
    "asyncio",
    "multipart",
)
_configured = False  # pylint: disable=invalid-name  # cờ trạng thái, không phải hằng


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


def _record_fields(record: logging.LogRecord) -> dict[str, Any]:
    """ctx + fields do _ContextFilter / StructLogger gắn động vào LogRecord, đã che trường nhạy cảm."""
    return _redact({**getattr(record, "ctx", {}), **getattr(record, "fields", {})})


def _timestamp(record: logging.LogRecord) -> str:
    return datetime.fromtimestamp(record.created).astimezone().isoformat(timespec="milliseconds")


_RESET, _BOLD, _DIM = "\033[0m", "\033[1m", "\033[2m"
_LEVEL_COLORS = {
    "DEBUG": "\033[36m",  # cyan
    "INFO": "\033[32m",  # xanh lá
    "WARNING": "\033[33m",  # vàng
    "ERROR": "\033[31m",  # đỏ
    "CRITICAL": "\033[1;37;41m",  # chữ trắng nền đỏ
}
_KEY_COLOR = "\033[34m"  # xanh dương


def _use_color(stream: Any) -> bool:
    """Chỉ tô màu khi in ra terminal. NO_COLOR=1 luôn tắt, FORCE_COLOR=1 luôn bật (quy ước chung)."""
    if os.getenv("NO_COLOR"):
        return False
    if os.getenv("FORCE_COLOR"):
        return True
    return hasattr(stream, "isatty") and stream.isatty()


class TextFormatter(logging.Formatter):
    """<thời gian> | <MỨC> | <logger> | <sự kiện> | k=v ... | <mô tả>

    Các cột ngăn cách bằng " | ", mỗi cột chỉ rộng vừa đủ:
    - MỨC: 7 ký tự (WARNING);
    - logger: tên dài nhất trong các logger đã tạo bằng get_logger, nới ra khi gặp tên dài hơn;
    - sự kiện: 20 ký tự, nới ra khi gặp tên dài hơn.
    Logger/sự kiện dài quá MAX_WIDTH (vd logger của thư viện ngoài) chỉ tràn ở dòng đó, không làm cột rộng mãi.
    Không có trường hoặc mô tả thì bỏ luôn cột đó. `color=True` tô màu (chỉ dùng cho terminal).
    """

    LEVEL_WIDTH = 7  # len("WARNING"); CRITICAL hiếm gặp, tràn 1 ký tự
    EVENT_WIDTH = 20  # vừa ~80% tên sự kiện trong code; tên sự kiện không biết trước nên cần mức khởi đầu
    MAX_WIDTH = 28

    def __init__(self, color: bool = False, logger_width: int | None = None, event_width: int = EVENT_WIDTH):
        super().__init__()
        self.color = color
        if logger_width is None:  # các module đã import xong lúc cấu hình log, nên đã biết tên logger
            logger_width = max((len(n) for n in _loggers), default=0)
        self.logger_width = min(logger_width, self.MAX_WIDTH)
        self.event_width = min(event_width, self.MAX_WIDTH)

    def _c(self, text: str, code: str) -> str:
        return f"{code}{text}{_RESET}" if self.color and code else text

    def _grow(self, width: int, text: str) -> int:
        return max(width, len(text)) if len(text) <= self.MAX_WIDTH else width

    def format(self, record: logging.LogRecord) -> str:
        event = getattr(record, "event", None) or "-"
        self.logger_width = self._grow(self.logger_width, record.name)
        self.event_width = self._grow(self.event_width, event)
        level_color = _LEVEL_COLORS.get(record.levelname, "")

        fields, msg = _record_fields(record), record.getMessage()
        # (nội dung, độ rộng căn, màu); cột cuối cùng không căn để dòng không có khoảng trắng thừa ở cuối
        cols: list[tuple[str, int, str]] = [
            (_timestamp(record), 0, _DIM),
            (record.levelname, self.LEVEL_WIDTH, level_color),
            (record.name, self.logger_width, _DIM),
            (event, self.event_width, _BOLD),
        ]
        rendered = [
            self._c(f"{text:<{width}}" if i < len(cols) - 1 or fields or msg else text, color)
            for i, (text, width, color) in enumerate(cols)
        ]
        if fields:
            rendered.append(" ".join(f"{self._c(k, _KEY_COLOR)}={_fmt_value(v)}" for k, v in fields.items()))
        if msg:
            # WARNING trở lên: tô mô tả theo màu của mức log cho dễ thấy
            rendered.append(self._c(msg, level_color) if record.levelno >= logging.WARNING else msg)
        line = self._c(" | ", _DIM).join(rendered)
        if record.exc_info:
            line += "\n" + self._c(self.formatException(record.exc_info), _LEVEL_COLORS["ERROR"])
        return line


class JsonFormatter(logging.Formatter):
    """Mỗi dòng một JSON, dành cho hệ thống gom log."""

    def format(self, record: logging.LogRecord) -> str:
        data = {
            "ts": _timestamp(record),
            "level": record.levelname,
            "logger": record.name,
            "event": getattr(record, "event", None),
            "message": record.getMessage(),
            **_record_fields(record),
        }
        if record.exc_info:
            data["exc"] = self.formatException(record.exc_info)
        return json.dumps(data, ensure_ascii=False, default=str)


def _make_handler(stream_or_path: Any, fmt: str) -> logging.Handler:
    is_file = isinstance(stream_or_path, (str, Path))
    handler = (
        logging.FileHandler(stream_or_path, encoding="utf-8") if is_file else logging.StreamHandler(stream_or_path)
    )
    handler.addFilter(_ContextFilter())
    color = not is_file and _use_color(stream_or_path)  # file log (vd logs/eval.log trên MLflow) không có mã màu
    handler.setFormatter(JsonFormatter() if fmt == "json" else TextFormatter(color=color))
    return handler


# ---------- cấu hình ----------
def setup_logging(level: str | None = None, fmt: str | None = None) -> None:
    """Cấu hình log cho cả tiến trình; gọi một lần ở điểm vào (CLI, API). Gọi lại không có tác dụng."""
    global _configured  # pylint: disable=global-statement
    if _configured:
        return
    level = (level or os.getenv("LOG_LEVEL") or "INFO").upper()
    fmt = (fmt or os.getenv("LOG_FORMAT") or "text").lower()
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
            self._logger.log(level, message, exc_info=exc_info, stacklevel=3, extra={"event": event, "fields": fields})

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
def log_duration(
    log: StructLogger, event: str, message: str = "", *, level: str = "info", **fields: Any
) -> Iterator[dict[str, Any]]:
    """Đo thời gian một khối. Trả về dict để bổ sung trường trong khối: `with log_duration(...) as f: f["x"] = 1`."""
    extra: dict[str, Any] = {}
    t0 = time.perf_counter()
    try:
        yield extra
    except Exception:
        log.exception(
            f"{event}.failed", message, duration_ms=round((time.perf_counter() - t0) * 1000, 1), **fields, **extra
        )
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
