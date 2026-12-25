"""`singletree replay FILE.jsonl`: replay an exported session and say where it differs."""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from pydantic import ValidationError

from singletree.events import Event
from singletree.replay.log import RecordingError
from singletree.replay.run import replay

_DIVERGED = 1
_BAD_FILE = 2


def add_replay_commands(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    parser = subparsers.add_parser(
        "replay",
        help="re-run the engine on an exported session, with no model and no sandbox, and "
        "report the first event that differs",
    )
    parser.add_argument(
        "file", metavar="FILE.jsonl", type=Path, help="a log written by `singletree export`"
    )
    parser.set_defaults(func=_replay)


async def _replay(args: argparse.Namespace) -> int:
    """Exit code 0 when the engine reproduced the log, 1 when it diverged, 2 on a bad file."""
    try:
        events = await asyncio.to_thread(_read_recording, args.file)
        report = await replay(events)
    except RecordingError as error:
        sys.stderr.write(f"singletree: {args.file}: {error}\n")
        return _BAD_FILE
    sys.stdout.write(report.describe() + "\n")
    return 0 if report.identical else _DIVERGED


def _read_recording(path: Path) -> list[Event]:
    """The events of an exported log, one JSON document per line. Raises RecordingError."""
    try:
        lines = path.read_text("utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as error:
        raise RecordingError(f"cannot be read: {error}") from error
    events: list[Event] = []
    for number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            events.append(Event.model_validate_json(line))
        except ValidationError as error:
            problem = error.errors()[0]
            where = ".".join(str(part) for part in problem["loc"])
            raise RecordingError(
                f"line {number} is not an event: {where}: {problem['msg']}"
            ) from error
    return events
