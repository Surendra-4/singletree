"""The sessions of the golden logs, played today: the recorder works, and a new session still
takes the course that `tests/replay/golden/` holds. A log that is missing or out of date is
printed as it would be recorded now."""

from __future__ import annotations

import asyncio

import pytest

from singletree.events import Event

from .record_golden import GOLDEN, SESSIONS, as_lines
from .stack import Client


@pytest.mark.parametrize("name", SESSIONS)
async def test_a_golden_session_takes_the_same_course_today(client: Client, name: str) -> None:
    events = await client.replays(await SESSIONS[name](client))

    golden = await asyncio.to_thread((GOLDEN / f"{name}.jsonl").read_text)
    recorded = [Event.model_validate_json(line) for line in golden.splitlines()]
    course = [event.data.type for event in events]
    assert course == [event.data.type for event in recorded], f"played now:\n{as_lines(events)}"
