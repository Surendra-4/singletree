"""What a log line looks like, in both formats, and who gets to log."""

from __future__ import annotations

import contextlib
import io
import json
import logging
import sys
from collections.abc import Iterator

import pytest

from singletree.logs import JsonFormatter, TextFormatter, configure_logging, request_id


def record(message: str = "drive failed", **extra: object) -> logging.LogRecord:
    made = logging.getLogger("singletree.test").makeRecord(
        "singletree.test", logging.WARNING, __file__, 1, message, (), None, extra=extra
    )
    made.created = 1_800_000_000.25
    return made


def failure() -> logging.LogRecord:
    made = record(session_id="ses_1")
    try:
        raise RuntimeError("the disk is full")
    except RuntimeError:
        made.exc_info = sys.exc_info()
    return made


@pytest.fixture
def in_a_request() -> Iterator[str]:
    token = request_id.set("req_1")
    yield "req_1"
    request_id.reset(token)


@contextlib.contextmanager
def bare_logging() -> Iterator[None]:
    """Logging as a process finds it that has set up nothing, put back afterwards. Not a
    fixture: pytest adds its own handlers only when the test itself begins."""
    root = logging.getLogger()
    handlers = root.handlers[:]
    levels = [(name, logging.getLogger(name).level) for name in (None, "singletree", "uvicorn")]
    root.handlers[:] = []
    try:
        yield
    finally:
        root.handlers[:] = handlers
        for name, level in levels:
            logging.getLogger(name).setLevel(level)


def test_a_text_line_ends_with_what_the_call_site_passed_in_extra() -> None:
    line = TextFormatter().format(record(session_id="ses_1", tool="run", wait_s=2.5))

    assert line.endswith(
        " WARNING singletree.test: drive failed session_id=ses_1 tool=run wait_s=2.5"
    )


def test_a_value_that_could_be_misread_is_quoted() -> None:
    line = TextFormatter().format(record(detail="no\nroom", path="a b", empty="", said='"x"=1'))

    assert line.endswith(r'detail="no\nroom" path="a b" empty="" said="\"x\"=1"')


def test_the_traceback_follows_the_line_with_the_fields() -> None:
    first, *rest = TextFormatter().format(failure()).splitlines()

    assert first.endswith("drive failed session_id=ses_1")
    assert rest[0] == "Traceback (most recent call last):"
    assert rest[-1] == "RuntimeError: the disk is full"


def test_a_json_line_is_one_object_with_the_fields_and_the_traceback() -> None:
    line = JsonFormatter().format(failure())

    assert "\n" not in line
    entry = json.loads(line)
    assert entry.pop("exception").endswith("RuntimeError: the disk is full")
    assert entry == {
        "time": "2027-01-15T08:00:00.250+00:00",
        "level": "warning",
        "logger": "singletree.test",
        "message": "drive failed",
        "session_id": "ses_1",
    }


@pytest.mark.parametrize("formatter", [TextFormatter(), JsonFormatter()])
def test_a_line_written_during_a_request_names_the_request(
    formatter: logging.Formatter, in_a_request: str
) -> None:
    assert in_a_request in formatter.format(record())


@pytest.mark.parametrize("formatter", [TextFormatter(), JsonFormatter()])
def test_a_line_written_outside_a_request_names_none(formatter: logging.Formatter) -> None:
    assert "request_id" not in formatter.format(record())


def test_the_coloured_copy_uvicorn_makes_of_a_message_is_left_out() -> None:
    line = JsonFormatter().format(record("started", color_message="\x1b[1mstarted"))

    assert "color_message" not in json.loads(line)


def test_only_the_server_itself_logs_below_warning(capsys: pytest.CaptureFixture[str]) -> None:
    with bare_logging():
        configure_logging("debug", "json")
        for name in ("singletree.engine", "uvicorn.error", "httpx"):
            for level in (logging.DEBUG, logging.WARNING):
                logging.getLogger(name).log(level, "said")

    lines = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    assert [(line["logger"], line["level"]) for line in lines] == [
        ("singletree.engine", "debug"),
        ("singletree.engine", "warning"),
        ("uvicorn.error", "debug"),
        ("uvicorn.error", "warning"),
        ("httpx", "warning"),
    ]


def test_configuring_twice_changes_the_format_and_does_not_double_the_lines(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with bare_logging():
        configure_logging()
        configure_logging("error", "json")
        logging.getLogger("singletree.engine").warning("too quiet")
        logging.getLogger("singletree.engine").error("said")

    (line,) = capsys.readouterr().err.splitlines()
    assert json.loads(line)["message"] == "said"


def test_a_process_that_logs_its_own_way_keeps_it(capsys: pytest.CaptureFixture[str]) -> None:
    own = io.StringIO()
    with bare_logging():
        logging.getLogger().addHandler(logging.StreamHandler(own))
        configure_logging()
        logging.getLogger("singletree.engine").warning("said")

    assert own.getvalue() == "said\n"
    assert capsys.readouterr().err == ""
