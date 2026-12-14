"""Chuẩn log của hệ thống.

Quy ước (chi tiết ở docs/chuan-log.md):

- Lấy logger bằng `LogManager().get_logger(__name__)`, không dùng `print` hay
  `logging.getLogger` trực tiếp.
- Mỗi dòng log là một **sự kiện**:
  `log.info("<miền>.<hành động>[.<kết quả>]", "<mô tả tiếng Việt>", khóa=giá_trị, ...)`.
  Tên sự kiện viết thường, không dấu, nối bằng dấu chấm; tên trường viết snake_case.
- Mức log: DEBUG chi tiết để gỡ lỗi; INFO mốc nghiệp vụ; WARNING bất thường nhưng
  vẫn chạy tiếp; ERROR thao tác thất bại (dùng `log.exception` trong khối `except`
  để kèm traceback).
- Trường chung gắn tự động cho mọi dòng trong một phạm vi:
  `with LogManager.bind_context(request_id=...):`.
- Đo thời gian: `with log.duration("skill.pull", version=7):` sinh `skill.pull`
  (kèm `duration_ms`) hoặc `skill.pull.failed` nếu có lỗi.
- Log ra stderr; stdout của CLI chỉ dành cho kết quả lệnh. Định dạng chọn bằng
  LOG_FORMAT=text|json, mức bằng LOG_LEVEL (`LogManager().setup()` một lần ở điểm
  vào). Trường có tên chứa password/secret/token/api_key/access_key/authorization
  bị che.
"""

from __future__ import annotations

import contextvars
import json
import logging
import os
import re
import sys
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from types import MappingProxyType
from typing import Any

from skillops.utils.singleton import Singleton

# mặc định bất biến: bind_context luôn tạo dict mới, không sửa giá trị dùng chung
_CONTEXT: contextvars.ContextVar[Mapping[str, Any]] = contextvars.ContextVar(
    "log_context", default=MappingProxyType({})
)
_SENSITIVE = ("password", "secret", "token", "api_key", "access_key", "authorization")
# số đếm token của LLM (input_tokens, tokens_per_sample...) không phải bí mật
_TOKEN_COUNT = re.compile(r"(^|_)tokens($|_)")
_NOISY_LIBS = (
    "mlflow",
    "urllib3",
    "botocore",
    "boto3",
    "s3transfer",
    "httpx",
    "httpcore",
    "alembic",
    "langchain",
    "langchain_core",
    "langgraph",
    "git",
    "asyncio",
    "multipart",
)
_RESET, _BOLD, _DIM = "\033[0m", "\033[1m", "\033[2m"
_LEVEL_COLORS = {
    "DEBUG": "\033[36m",  # cyan
    "INFO": "\033[32m",  # xanh lá
    "WARNING": "\033[33m",  # vàng
    "ERROR": "\033[31m",  # đỏ
    "CRITICAL": "\033[1;37;41m",  # chữ trắng nền đỏ
}
_KEY_COLOR = "\033[34m"  # xanh dương


# ---------- định dạng ----------
class BaseFormatter(logging.Formatter):
    """Phần dùng chung của các formatter: che trường nhạy cảm, thời gian ISO."""

    @staticmethod
    def sensitive(key: str) -> bool:
        """Tên trường cần che: chứa password / secret / token... trừ số đếm token."""
        k = key.lower()
        return not _TOKEN_COUNT.search(k) and any(s in k for s in _SENSITIVE)

    @staticmethod
    def redact(fields: Mapping[str, Any]) -> dict[str, Any]:
        """Che trường nhạy cảm, bỏ trường rỗng (None)."""
        return {
            k: "***" if BaseFormatter.sensitive(k) else v
            for k, v in fields.items()
            if v is not None
        }

    @classmethod
    def record_fields(cls, record: logging.LogRecord) -> dict[str, Any]:
        """Trường ctx + fields gắn vào record, đã che trường nhạy cảm."""
        return cls.redact(
            {**getattr(record, "ctx", {}), **getattr(record, "fields", {})}
        )

    @staticmethod
    def timestamp(record: logging.LogRecord) -> str:
        """Thời gian của record theo ISO 8601, giờ địa phương, tới mili giây."""
        return (
            datetime.fromtimestamp(record.created)
            .astimezone()
            .isoformat(timespec="milliseconds")
        )


class ContextFilter(logging.Filter):
    """Gắn context (bind_context) và giá trị mặc định cho log từ thư viện ngoài."""

    def filter(self, record: logging.LogRecord) -> bool:
        """Gắn ctx, event, fields mặc định; luôn cho record đi tiếp."""
        record.ctx = _CONTEXT.get()
        record.event = getattr(record, "event", None)
        record.fields = getattr(record, "fields", {})
        return True


class TextFormatter(BaseFormatter):
    """<thời gian> | <MỨC> | <logger> | <sự kiện> | k=v ... | <mô tả>

    Các cột ngăn cách bằng " | ", mỗi cột chỉ rộng vừa đủ:
    - MỨC: 7 ký tự (WARNING);
    - logger: tên dài nhất trong các logger tạo bằng LogManager().get_logger, nới ra
      khi gặp tên dài hơn;
    - sự kiện: 20 ký tự, nới ra khi gặp tên dài hơn.
    Logger/sự kiện dài quá MAX_WIDTH (vd logger của thư viện ngoài) chỉ tràn ở dòng
    đó, không làm cột rộng mãi. Không có trường hoặc mô tả thì bỏ luôn cột đó.
    `color=True` tô màu (chỉ dùng cho terminal).
    """

    LEVEL_WIDTH = 7  # len("WARNING"); CRITICAL hiếm gặp, tràn 1 ký tự
    # vừa ~80% tên sự kiện trong code; tên sự kiện không biết trước nên cần mức đầu
    EVENT_WIDTH = 20
    MAX_WIDTH = 28

    def __init__(
        self,
        color: bool = False,
        logger_width: int | None = None,
        event_width: int = EVENT_WIDTH,
    ):
        """color: tô màu; logger_width bỏ trống: tên logger dài nhất đã tạo."""
        super().__init__()
        self.color = color
        if (
            logger_width is None
        ):  # các module đã import xong lúc cấu hình log, nên đã biết tên logger
            logger_width = max((len(n) for n in LogManager().loggers), default=0)
        self.logger_width = min(logger_width, self.MAX_WIDTH)
        self.event_width = min(event_width, self.MAX_WIDTH)

    @staticmethod
    def fmt_value(v: Any) -> str:
        """Chuỗi có khoảng trắng / ký tự đặc biệt thì đặt trong ngoặc kép.

        Giá trị khác in dạng JSON gọn.
        """
        if isinstance(v, str):
            return (
                json.dumps(v, ensure_ascii=False)
                if (not v or any(c in v for c in ' "=|\n'))
                else v
            )
        if isinstance(v, float):
            v = round(v, 4)
        return json.dumps(v, ensure_ascii=False, default=str, separators=(",", ":"))

    def _c(self, text: str, code: str) -> str:
        """Bọc text bằng mã màu khi bật màu."""
        return f"{code}{text}{_RESET}" if self.color and code else text

    def _grow(self, width: int, text: str) -> int:
        """Nới độ rộng cột theo text, trừ khi text dài quá MAX_WIDTH."""
        return max(width, len(text)) if len(text) <= self.MAX_WIDTH else width

    def format(self, record: logging.LogRecord) -> str:
        """Một dòng log dạng cột ngăn cách bằng " | "."""
        event = getattr(record, "event", None) or "-"
        self.logger_width = self._grow(self.logger_width, record.name)
        self.event_width = self._grow(self.event_width, event)
        level_color = _LEVEL_COLORS.get(record.levelname, "")

        fields, msg = self.record_fields(record), record.getMessage()
        # (nội dung, độ rộng căn, màu); cột cuối không căn để cuối dòng không có khoảng
        # trắng thừa
        cols: list[tuple[str, int, str]] = [
            (self.timestamp(record), 0, _DIM),
            (record.levelname, self.LEVEL_WIDTH, level_color),
            (record.name, self.logger_width, _DIM),
            (event, self.event_width, _BOLD),
        ]
        rendered = [
            self._c(
                f"{text:<{width}}" if i < len(cols) - 1 or fields or msg else text,
                color,
            )
            for i, (text, width, color) in enumerate(cols)
        ]
        if fields:
            rendered.append(
                " ".join(
                    f"{self._c(k, _KEY_COLOR)}={self.fmt_value(v)}"
                    for k, v in fields.items()
                )
            )
        if msg:
            # WARNING trở lên: tô mô tả theo màu của mức log cho dễ thấy
            rendered.append(
                self._c(msg, level_color) if record.levelno >= logging.WARNING else msg
            )
        line = self._c(" | ", _DIM).join(rendered)
        if record.exc_info:
            line += "\n" + self._c(
                self.formatException(record.exc_info), _LEVEL_COLORS["ERROR"]
            )
        return line


class JsonFormatter(BaseFormatter):
    """Mỗi dòng một JSON, dành cho hệ thống gom log."""

    def format(self, record: logging.LogRecord) -> str:
        """Một dòng JSON: thời gian, mức, logger, sự kiện, trường, mô tả."""
        data = {
            "ts": self.timestamp(record),
            "level": record.levelname,
            "logger": record.name,
            "event": getattr(record, "event", None),
            "message": record.getMessage(),
            **self.record_fields(record),
        }
        if record.exc_info:
            data["exc"] = self.formatException(record.exc_info)
        return json.dumps(data, ensure_ascii=False, default=str)


# ---------- logger ----------
class StructLogger:
    """Logger theo chuẩn sự kiện: log.info("eval.done", "Chấm xong", accuracy=1.0)."""

    def __init__(self, name: str):
        """Bọc logging.Logger cùng tên."""
        self._logger = logging.getLogger(name)

    def _emit(
        self,
        level: int,
        event: str,
        message: str,
        exc_info: bool,
        fields: dict[str, Any],
    ) -> None:
        """Ghi một sự kiện nếu mức log đang bật (stacklevel trỏ về nơi gọi)."""
        if self._logger.isEnabledFor(level):
            self._logger.log(
                level,
                message,
                exc_info=exc_info,
                stacklevel=3,
                extra={"event": event, "fields": fields},
            )

    def debug(self, event: str, message: str = "", **fields: Any) -> None:
        """Sự kiện mức DEBUG: chi tiết để gỡ lỗi."""
        self._emit(logging.DEBUG, event, message, False, fields)

    def info(self, event: str, message: str = "", **fields: Any) -> None:
        """Sự kiện mức INFO: mốc nghiệp vụ."""
        self._emit(logging.INFO, event, message, False, fields)

    def warning(self, event: str, message: str = "", **fields: Any) -> None:
        """Sự kiện mức WARNING: bất thường nhưng vẫn chạy tiếp."""
        self._emit(logging.WARNING, event, message, False, fields)

    def error(self, event: str, message: str = "", **fields: Any) -> None:
        """Sự kiện mức ERROR: thao tác thất bại."""
        self._emit(logging.ERROR, event, message, False, fields)

    def exception(self, event: str, message: str = "", **fields: Any) -> None:
        """Dùng trong khối except: mức ERROR, kèm traceback."""
        self._emit(logging.ERROR, event, message, True, fields)

    @contextmanager
    def duration(
        self, event: str, message: str = "", *, level: str = "info", **fields: Any
    ) -> Iterator[dict[str, Any]]:
        """Đo thời gian một khối, trả về dict để bổ sung trường trong khối.

        Vd: `with log.duration(...) as f: f["x"] = 1`.

        Khối lỗi -> sự kiện `<event>.failed` mức ERROR kèm traceback, rồi ném lại lỗi.
        """
        extra: dict[str, Any] = {}
        t0 = time.perf_counter()
        try:
            yield extra
        except Exception:
            self.exception(
                f"{event}.failed",
                message,
                duration_ms=round((time.perf_counter() - t0) * 1000, 1),
                **fields,
                **extra,
            )
            raise
        getattr(self, level)(
            event,
            message,
            duration_ms=round((time.perf_counter() - t0) * 1000, 1),
            **fields,
            **extra,
        )

    @staticmethod
    def preview(text: str, limit: int = 80) -> str:
        """Rút gọn văn bản người dùng trước khi log (chỉ dùng ở mức DEBUG)."""
        return text if len(text) <= limit else text[: limit - 1] + "…"


# ---------- quản lý ----------
class LogManager(metaclass=Singleton):
    """Singleton: cấu hình log của cả tiến trình và danh sách logger đã tạo."""

    def __init__(self) -> None:
        """Chưa cấu hình; chưa có logger nào."""
        self.configured = False
        self.loggers: dict[str, StructLogger] = {}

    def get_logger(self, name: str) -> StructLogger:
        """StructLogger theo tên module; mỗi tên một instance."""
        if name not in self.loggers:
            self.loggers[name] = StructLogger(name)
        return self.loggers[name]

    def setup(self, level: str | None = None, fmt: str | None = None) -> None:
        """Cấu hình log cho cả tiến trình, một lần ở điểm vào (CLI, API).

        Gọi lại không có tác dụng.
        """
        if self.configured:
            return
        level = (level or os.getenv("LOG_LEVEL") or "INFO").upper()
        fmt = (fmt or os.getenv("LOG_FORMAT") or "text").lower()
        root = logging.getLogger()
        root.handlers[:] = [self.make_handler(sys.stderr, fmt)]
        root.setLevel(level)
        # thư viện ngoài: chỉ hiện từ WARNING, đi qua cùng định dạng của hệ thống
        for name in _NOISY_LIBS:
            lib = logging.getLogger(name)
            lib.handlers[:] = []  # mlflow tự gắn handler riêng và tắt propagate
            lib.propagate = True
            lib.setLevel(max(logging.WARNING, logging.getLevelName(level)))
        logging.captureWarnings(True)
        self.configured = True

    @staticmethod
    def use_color(stream: Any) -> bool:
        """Chỉ tô màu khi ra terminal; NO_COLOR=1 luôn tắt, FORCE_COLOR=1 luôn bật."""
        if os.getenv("NO_COLOR"):
            return False
        if os.getenv("FORCE_COLOR"):
            return True
        return hasattr(stream, "isatty") and stream.isatty()

    @classmethod
    def make_handler(cls, stream_or_path: Any, fmt: str) -> logging.Handler:
        """Handler ra stream hoặc file với formatter theo fmt (text / json)."""
        is_file = isinstance(stream_or_path, (str, Path))
        handler = (
            logging.FileHandler(stream_or_path, encoding="utf-8")
            if is_file
            else logging.StreamHandler(stream_or_path)
        )
        handler.addFilter(ContextFilter())
        # file log (vd logs/eval.log trên MLflow) không màu
        color = not is_file and cls.use_color(stream_or_path)
        handler.setFormatter(
            JsonFormatter() if fmt == "json" else TextFormatter(color=color)
        )
        return handler

    @staticmethod
    @contextmanager
    def bind_context(**fields: Any) -> Iterator[None]:
        """Gắn các trường cho mọi dòng log trong khối (kể cả log của hàm được gọi)."""
        token = _CONTEXT.set({**_CONTEXT.get(), **fields})
        try:
            yield
        finally:
            _CONTEXT.reset(token)

    @contextmanager
    def capture(self, path: str | Path, fmt: str = "text") -> Iterator[Path]:
        """Ghi thêm mọi log trong khối ra file (ví dụ để đính kèm vào run MLflow)."""
        path = Path(path)
        handler = self.make_handler(path, fmt)
        handler.setLevel(logging.DEBUG)
        root = logging.getLogger()
        root.addHandler(handler)
        try:
            yield path
        finally:
            root.removeHandler(handler)
            handler.close()
