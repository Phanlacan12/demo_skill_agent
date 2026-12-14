"""Chuẩn log: formatter text / json, context, duration, capture, màu và căn cột.

ctx / event / fields được gắn động vào LogRecord nên đọc bằng getattr.
"""

import json
import logging
import re

import pytest

from skillops.utils import LogManager, StructLogger
from skillops.utils.log import (
    BaseFormatter,
    ContextFilter,
    JsonFormatter,
    TextFormatter,
)

ANSI = re.compile(r"\033\[[0-9;]*m")


class Records:
    """Tạo LogRecord thử như StructLogger tạo."""

    @staticmethod
    def make(event="demo.event", message="mô tả", **fields):
        """Record đã qua ContextFilter, mang event và fields."""
        record = logging.LogRecord("t", logging.INFO, __file__, 1, message, None, None)
        setattr(record, "event", event)
        setattr(record, "fields", fields)
        ContextFilter().filter(record)
        return record

    @classmethod
    def format_as(cls, fmt, name, level, event, message="mô tả", **fields):
        """Định dạng một record với logger / mức cho trước."""
        record = cls.make(event=event, message=message, **fields)
        record.name, record.levelno = name, level
        record.levelname = logging.getLevelName(level)
        return fmt.format(record)

    @staticmethod
    def strip_ansi(text):
        """Bỏ mã màu ANSI."""
        return ANSI.sub("", text)


class TtyStream:
    """Stream giả, isatty trả giá trị cho trước."""

    def __init__(self, tty):
        """tty: kết quả của isatty()."""
        self.tty = tty

    def isatty(self):
        """Có phải terminal không."""
        return self.tty


def test_redact_masks_sensitive_and_drops_none():
    """Trường nhạy cảm bị che, trường None bị bỏ."""
    fields = {"api_key": "x", "AWS_SECRET_ACCESS_KEY": "y", "user": "an", "rong": None}
    assert BaseFormatter.redact(fields) == {
        "api_key": "***",
        "AWS_SECRET_ACCESS_KEY": "***",
        "user": "an",
    }


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("abc", "abc"),
        ("có khoảng", '"có khoảng"'),
        ("", '""'),
        (0.123456, "0.1235"),
        ([1, 2], "[1,2]"),
        (None, "null"),
    ],
)
def test_fmt_value(raw, expected):
    """Chuỗi có khoảng trắng trong ngoặc kép, số làm tròn, còn lại JSON gọn."""
    assert TextFormatter.fmt_value(raw) == expected


def test_preview():
    """Cắt văn bản dài, thêm dấu …"""
    assert StructLogger.preview("ngắn") == "ngắn"
    out = StructLogger.preview("a" * 100, limit=10)
    assert len(out) == 10 and out.endswith("…")


def test_text_formatter_with_context():
    """Dòng text có mức, sự kiện, context, trường đã che, mô tả ở cuối."""
    with LogManager.bind_context(request_id="r1"):
        record = Records.make(version=3, password="p")
    line = TextFormatter().format(record)
    assert "INFO" in line and "demo.event" in line
    assert "request_id=r1" in line and "version=3" in line
    assert "password=***" in line
    assert line.endswith("| mô tả")


def test_json_formatter():
    """Dòng JSON có event, message, trường đã che."""
    data = json.loads(JsonFormatter().format(Records.make(token="t", n=1)))
    assert data["event"] == "demo.event"
    assert data["message"] == "mô tả"
    assert data["n"] == 1 and data["token"] == "***"


def test_bind_context_is_restored():
    """Context lồng nhau được khôi phục khi ra khỏi khối."""
    with LogManager.bind_context(a=1):
        with LogManager.bind_context(b=2):
            assert getattr(Records.make(), "ctx") == {"a": 1, "b": 2}
        assert getattr(Records.make(), "ctx") == {"a": 1}
    assert getattr(Records.make(), "ctx") == {}


def test_logger_is_shared_per_name():
    """LogManager singleton, mỗi tên một StructLogger."""
    manager = LogManager()
    assert manager is LogManager()
    assert manager.get_logger("test.same") is manager.get_logger("test.same")


def test_duration_success_and_failure(caplog):
    """Khối thành công -> sự kiện kèm duration_ms; khối lỗi -> <event>.failed."""
    log = LogManager().get_logger("test.duration")
    with caplog.at_level(logging.DEBUG, logger="test.duration"):
        with log.duration("job.run", version=1) as f:
            f["extra"] = "x"
        with pytest.raises(ValueError), log.duration("job.run"):
            raise ValueError("hỏng")

    ok, failed = caplog.records
    ok_fields = getattr(ok, "fields")
    assert getattr(ok, "event") == "job.run" and ok.levelno == logging.INFO
    assert ok_fields["version"] == 1 and ok_fields["extra"] == "x"
    assert "duration_ms" in ok_fields
    assert getattr(failed, "event") == "job.run.failed"
    assert failed.levelno == logging.ERROR and failed.exc_info


def test_capture_writes_file(tmp_path):
    """capture chỉ ghi log trong khối ra file."""
    log = LogManager().get_logger("test.capture")
    logging.getLogger("test.capture").setLevel(logging.DEBUG)
    with LogManager().capture(tmp_path / "out.log") as path:
        log.info("capture.inside", "trong khối", n=1)
    log.info("capture.outside", "ngoài khối")
    text = path.read_text(encoding="utf-8")
    assert "capture.inside" in text and "n=1" in text
    assert "capture.outside" not in text


# ---------- màu và căn cột ----------
def test_columns_separated_by_pipe():
    """Các cột ngăn cách bằng " | "."""
    fmt = TextFormatter(logger_width=8, event_width=9)
    line = Records.format_as(fmt, "pipeline", logging.INFO, "eval.done", accuracy=1.0)
    ts, level, logger, event, fields, message = line.split(" | ")
    assert ts.startswith("20") and level == "INFO   " and logger == "pipeline"
    assert (event, fields, message) == ("eval.done", "accuracy=1.0", "mô tả")


def test_columns_are_aligned():
    """Trường bắt đầu ở cùng cột với logger / mức khác nhau."""
    fmt = TextFormatter(logger_width=17)
    lines = [
        Records.format_as(fmt, "api", logging.INFO, "http.request", n=1),
        Records.format_as(fmt, "skillops.registry", logging.WARNING, "x", n=1),
    ]
    assert lines[0].index("n=1") == lines[1].index("n=1")


def test_widths_just_fit_and_grow():
    """Cột vừa đủ rộng, nới ra khi gặp tên dài hơn."""
    fmt = TextFormatter(logger_width=3, event_width=3)
    line = Records.format_as(fmt, "api", logging.INFO, "a.b", n=1)
    assert " | api | a.b | n=1 | " in line  # không đệm thừa
    Records.format_as(fmt, "skillops.offline_model", logging.INFO, "mot.su.kien.dai")
    widths = (fmt.logger_width, fmt.event_width)
    assert widths == (len("skillops.offline_model"), len("mot.su.kien.dai"))


def test_default_logger_width_from_registered_loggers():
    """Độ rộng mặc định theo tên logger dài nhất đã tạo."""
    LogManager().get_logger("test.mot.logger.ten.dai")
    assert TextFormatter().logger_width >= len("test.mot.logger.ten.dai")


def test_very_long_names_do_not_widen_columns():
    """Tên dài quá MAX_WIDTH chỉ tràn ở dòng đó."""
    fmt = TextFormatter(logger_width=8)
    name = "mlflow.tracking._tracking_service.client"
    Records.format_as(fmt, name, logging.WARNING, "-")
    assert fmt.logger_width == 8


def test_no_trailing_spaces():
    """Cuối dòng không có khoảng trắng thừa, kể cả khi tô màu."""
    fmt = TextFormatter(logger_width=20, event_width=20)
    for color in (False, True):
        fmt.color = color
        line = Records.strip_ansi(
            Records.format_as(fmt, "api", logging.INFO, "x", message="")
        )
        assert not line.endswith(" ") and line.endswith("| x")


def test_color_only_changes_styling():
    """Bản tô màu bỏ mã màu thì giống hệt bản thường."""
    record = Records.make(token="t", n=1)
    plain = TextFormatter().format(record)
    colored = TextFormatter(color=True).format(record)
    assert "\033[" not in plain and "\033[32m" in colored  # INFO màu xanh lá
    assert Records.strip_ansi(colored) == plain


@pytest.mark.parametrize(
    "env, tty, expected",
    [
        ({}, True, True),
        ({}, False, False),
        ({"NO_COLOR": "1"}, True, False),
        ({"FORCE_COLOR": "1"}, False, True),
    ],
)
def test_use_color(monkeypatch, env, tty, expected):
    """Màu theo terminal; NO_COLOR / FORCE_COLOR ghi đè."""
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("FORCE_COLOR", raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    assert LogManager.use_color(TtyStream(tty)) is expected


def test_file_log_never_colored(tmp_path, monkeypatch):
    """File log không có mã màu kể cả FORCE_COLOR=1."""
    monkeypatch.setenv("FORCE_COLOR", "1")
    log = LogManager().get_logger("test.nocolor")
    logging.getLogger("test.nocolor").setLevel(logging.DEBUG)
    with LogManager().capture(tmp_path / "out.log") as path:
        log.warning("file.event", "cảnh báo", n=1)
    assert "\033[" not in path.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "key, hidden",
    [
        ("token", True),
        ("api_token", True),
        ("access_key", True),
        ("input_tokens", False),
        ("total_tokens", False),
        ("tokens_per_sample", False),
    ],
)
def test_token_counts_are_not_redacted(key, hidden):
    """Che khóa bí mật (token, api_token) nhưng giữ số đếm token của LLM."""
    from skillops.utils.log import BaseFormatter

    assert (BaseFormatter.redact({key: 5})[key] == "***") is hidden
