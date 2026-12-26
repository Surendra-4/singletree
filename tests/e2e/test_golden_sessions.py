"""The sessions of the golden logs, played today: the recorder works, and a new session still
takes the course that the log in `tests/replay/golden/` holds. A log that is out of date is
printed as it would be recorded now, so it can also be recorded again from the output of CI."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from singletree.events import Event
from singletree.replay import replay

from .record_golden import GOLDEN, SESSIONS, record


def events_of(log: str) -> list[Event]:
    return [Event.model_validate_json(line) for line in log.splitlines()]


@pytest.mark.parametrize("name", SESSIONS)
async def test_a_golden_session_takes_the_same_course_today(name: str, tmp_path: Path) -> None:
    played = await asyncio.to_thread((await record(name, tmp_path)).read_text)
    golden = await asyncio.to_thread((GOLDEN / f"{name}.jsonl").read_text)

    course = [event.data.type for event in events_of(golden)]
    assert [event.data.type for event in events_of(played)] == course, played
    assert (await replay(events_of(golden))).identical, played
