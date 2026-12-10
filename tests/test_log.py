# pylint: disable=no-member  # ctx/event/fields được gắn động vào LogRecord
import json
import logging

import pytest

from skillops.utils import bind_context, capture_logs, get_logger, log_duration, preview
from skillops.utils.log import JsonFormatter, TextFormatter, _ContextFilter, _fmt_value, _redact


def make_record(event="demo.event", message="mô tả", **fields):
    record = logging.LogRecord("t", logging.INFO, __file__, 1, message, None, None)
    record.event, record.fields = event, fields
    _ContextFilter().filter(record)
    record.fields = fields
    return record


def test_redact_masks_sensitive_and_drops_none():
    out = _redact({"api_key": "x", "AWS_SECRET_ACCESS_KEY": "y", "user": "an", "empty": None})
    assert out == {"api_key": "***", "AWS_SECRET_ACCESS_KEY": "***", "user": "an"}


@pytest.mark.parametrize(
    "value, expected",
    [
        ("abc", "abc"),
        ("có khoảng", '"có khoảng"'),
        ("", '""'),
        (0.123456, "0.1235"),
        ([1, 2], "[1,2]"),
        (None, "null"),
    ],
)
def test_fmt_value(value, expected):
    assert _fmt_value(value) == expected


def test_preview():
    assert preview("ngắn") == "ngắn"
    out = preview("a" * 100, limit=10)
    assert len(out) == 10 and out.endswith("…")


def test_text_formatter_with_context():
    with bind_context(request_id="r1"):
        record = make_record(version=3, password="p")
    line = TextFormatter().format(record)
    assert "INFO" in line and "demo.event" in line
    assert "request_id=r1" in line and "version=3" in line
    assert "password=***" in line
    assert line.endswith("| mô tả")


def test_json_formatter():
    data = json.loads(JsonFormatter().format(make_record(token="t", n=1)))
    assert data["event"] == "demo.event"
    assert data["message"] == "mô tả"
    assert data["n"] == 1 and data["token"] == "***"


def test_bind_context_is_restored():
    with bind_context(a=1):
        with bind_context(b=2):
            assert make_record().ctx == {"a": 1, "b": 2}
        assert make_record().ctx == {"a": 1}
    assert make_record().ctx == {}


def test_log_duration_success_and_failure(caplog):
    log = get_logger("test.duration")
    with caplog.at_level(logging.DEBUG, logger="test.duration"):
        with log_duration(log, "job.run", version=1) as f:
            f["extra"] = "x"
        with pytest.raises(ValueError), log_duration(log, "job.run"):
            raise ValueError("hỏng")

    ok, failed = caplog.records
    assert ok.event == "job.run" and ok.levelno == logging.INFO
    assert ok.fields["version"] == 1 and ok.fields["extra"] == "x" and "duration_ms" in ok.fields
    assert failed.event == "job.run.failed" and failed.levelno == logging.ERROR and failed.exc_info


def test_capture_logs_writes_file(tmp_path):
    log = get_logger("test.capture")
    logging.getLogger("test.capture").setLevel(logging.DEBUG)
    with capture_logs(tmp_path / "out.log") as path:
        log.info("capture.inside", "trong khối", n=1)
    log.info("capture.outside", "ngoài khối")
    text = path.read_text(encoding="utf-8")
    assert "capture.inside" in text and "n=1" in text
    assert "capture.outside" not in text


# ---------- màu và căn cột ----------
def strip_ansi(text):
    import re

    return re.sub(r"\033\[[0-9;]*m", "", text)


def format_as(fmt, name, level, event, message="mô tả", **fields):
    record = make_record(event=event, message=message, **fields)
    record.name, record.levelno, record.levelname = name, level, logging.getLevelName(level)
    return fmt.format(record)


def test_columns_separated_by_pipe():
    line = format_as(TextFormatter(logger_width=8, event_width=9), "pipeline", logging.INFO, "eval.done", accuracy=1.0)
    ts, level, logger, event, fields, message = line.split(" | ")
    assert ts.startswith("20") and level == "INFO   " and logger == "pipeline"
    assert (event, fields, message) == ("eval.done", "accuracy=1.0", "mô tả")


def test_columns_are_aligned():
    fmt = TextFormatter(logger_width=17)
    lines = [
        format_as(fmt, "api", logging.INFO, "http.request", n=1),
        format_as(fmt, "skillops.registry", logging.WARNING, "x", n=1),
    ]
    assert lines[0].index("n=1") == lines[1].index("n=1")


def test_widths_just_fit_and_grow():
    fmt = TextFormatter(logger_width=3, event_width=3)
    line = format_as(fmt, "api", logging.INFO, "a.b", n=1)
    assert " | api | a.b | n=1 | " in line  # không đệm thừa
    format_as(fmt, "skillops.offline_model", logging.INFO, "mot.su.kien.rat.dai")
    assert (fmt.logger_width, fmt.event_width) == (len("skillops.offline_model"), len("mot.su.kien.rat.dai"))


def test_default_logger_width_from_registered_loggers():
    get_logger("test.mot.logger.ten.dai")
    assert TextFormatter().logger_width >= len("test.mot.logger.ten.dai")


def test_very_long_names_do_not_widen_columns():
    fmt = TextFormatter(logger_width=8)
    format_as(fmt, "mlflow.tracking._tracking_service.client", logging.WARNING, "-")
    assert fmt.logger_width == 8


def test_no_trailing_spaces():
    fmt = TextFormatter(logger_width=20, event_width=20)
    for color in (False, True):
        fmt.color = color
        assert not strip_ansi(format_as(fmt, "api", logging.INFO, "x", message="")).endswith(" ")
        assert strip_ansi(format_as(fmt, "api", logging.INFO, "x", message="")).endswith("| x")


def test_color_only_changes_styling():
    record = make_record(token="t", n=1)
    plain, colored = TextFormatter().format(record), TextFormatter(color=True).format(record)
    assert "\033[" not in plain and "\033[32m" in colored  # INFO màu xanh lá
    assert strip_ansi(colored) == plain


@pytest.mark.parametrize(
    "env, isatty, expected",
    [({}, True, True), ({}, False, False), ({"NO_COLOR": "1"}, True, False), ({"FORCE_COLOR": "1"}, False, True)],
)
def test_use_color(monkeypatch, env, isatty, expected):
    from skillops.utils.log import _use_color

    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("FORCE_COLOR", raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)

    class Stream:
        def isatty(self):
            return isatty

    assert _use_color(Stream()) is expected


def test_file_log_never_colored(tmp_path, monkeypatch):
    monkeypatch.setenv("FORCE_COLOR", "1")
    log = get_logger("test.nocolor")
    logging.getLogger("test.nocolor").setLevel(logging.DEBUG)
    with capture_logs(tmp_path / "out.log") as path:
        log.warning("file.event", "cảnh báo", n=1)
    assert "\033[" not in path.read_text(encoding="utf-8")
