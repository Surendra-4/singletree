"""How log lines look: text for a person to read, or one JSON object per line for a pipeline.

Both show what a call site passed in `extra` and, on every line written while an HTTP request is
handled, the id of that request.
"""

from __future__ import annotations

import json
import logging
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Literal

LogLevel = Literal["debug", "info", "warning", "error"]
LogFormat = Literal["text", "json"]

# The id of the HTTP request this context works for. A task started meanwhile inherits it.
request_id: ContextVar[str | None] = ContextVar("request_id", default=None)

_HANDLER_NAME = "singletree"
# What a record holds besides `extra`. uvicorn adds a copy of its messages with colour codes.
_NOT_EXTRA = frozenset(vars(logging.makeLogRecord({}))) | {"message", "asctime", "color_message"}


def configure_logging(level: LogLevel = "info", log_format: LogFormat = "text") -> None:
    """Log to stderr. Called again, it replaces what it set up before.

    `level` is for the server itself. Other libraries only get to log warnings: httpx, for
    one, logs the URL of every request it sends.

    A process that already logs its own way (a test runner, a program that embeds this one)
    is left as it is.
    """
    root = logging.getLogger()
    if any(handler.name != _HANDLER_NAME for handler in root.handlers):
        return
    handler = logging.StreamHandler()
    handler.name = _HANDLER_NAME
    handler.setFormatter(JsonFormatter() if log_format == "json" else TextFormatter())
    ours = logging.getLevelNamesMapping()[level.upper()]
    logging.basicConfig(level=max(ours, logging.WARNING), handlers=[handler], force=True)
    for name in ("singletree", "uvicorn"):
        logging.getLogger(name).setLevel(ours)


class TextFormatter(logging.Formatter):
    """`<time> <level> <logger>: <message> name=value ...`, then the traceback if there is one."""

    def __init__(self) -> None:
        super().__init__("%(asctime)s %(levelname)s %(name)s: %(message)s")

    def formatMessage(self, record: logging.LogRecord) -> str:
        fields = "".join(f" {name}={_plain(value)}" for name, value in _fields(record).items())
        return super().formatMessage(record) + fields


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        line: dict[str, object] = {
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname.lower(),
            "logger": record.name,
            "message": record.getMessage(),
            **_fields(record),
        }
        if record.exc_info:
            line["exception"] = self.formatException(record.exc_info)
        return json.dumps(line, default=str)


def _fields(record: logging.LogRecord) -> dict[str, object]:
    fields = {name: value for name, value in vars(record).items() if name not in _NOT_EXTRA}
    current = request_id.get()
    if current is not None:
        fields["request_id"] = current
    return fields


def _plain(value: object) -> str:
    """The value as it is when it cannot be misread, else quoted: a value with a line break in
    it must not look like a line of its own."""
    text = str(value)
    bare = text != "" and text.isprintable() and not set(text) & set(' "=')
    return text if bare else json.dumps(text)
