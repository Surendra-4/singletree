"""The sessions of the golden logs, played today: the recorder works, and a new session still
takes the course that the log in `tests/replay/golden/` holds."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from .record_golden import GOLDEN, SESSIONS, record


def course(log: str) -> list[str]:
    return [json.loads(line)["data"]["type"] for line in log.splitlines()]


@pytest.mark.parametrize("name", SESSIONS)
async def test_a_golden_session_takes_the_same_course_today(name: str, tmp_path: Path) -> None:
    played = await asyncio.to_thread((await record(name, tmp_path)).read_text)
    golden = await asyncio.to_thread((GOLDEN / f"{name}.jsonl").read_text)

    # The message is the log as it would be recorded now.
    assert course(played) == course(golden), played
