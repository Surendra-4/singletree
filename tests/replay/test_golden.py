"""Sessions recorded by an earlier version, replayed by this one. See `golden/README.md`."""

from __future__ import annotations

from pathlib import Path

import pytest

from singletree.events import (
    ApprovalResolved,
    CancelRequested,
    CheckCompleted,
    Event,
    RunCompleted,
    SessionCreated,
)
from singletree.replay import replay

GOLDEN = Path(__file__).with_name("golden")
NAMES = ("approval-and-checks", "fork", "plain-answer")


def recorded(name: str) -> list[Event]:
    lines = (GOLDEN / f"{name}.jsonl").read_text().splitlines()
    return [Event.model_validate_json(line) for line in lines]


def test_every_golden_log_is_replayed() -> None:
    assert tuple(sorted(file.stem for file in GOLDEN.glob("*.jsonl"))) == NAMES


@pytest.mark.parametrize("name", NAMES)
async def test_a_past_session_replays_as_it_was_recorded(name: str) -> None:
    report = await replay(recorded(name))

    assert report.identical, (
        f"{name} {report.describe()}. Sessions that users have stored would replay differently "
        "too: tests/replay/golden/README.md says when that is right and what to do then."
    )


def test_the_golden_logs_hold_what_they_are_kept_for() -> None:
    """A log that was recorded again and lost its point would still replay identically."""
    answer = [event.data for event in recorded("plain-answer")]
    checked = [event.data for event in recorded("approval-and-checks")]
    fork = [event.data for event in recorded("fork")]

    assert [(d.status, d.verified) for d in answer if isinstance(d, RunCompleted)] == [
        ("completed", None)
    ]
    assert [d.decision for d in checked if isinstance(d, ApprovalResolved)] == ["allow", "deny"]
    assert [d.ok for d in checked if isinstance(d, CheckCompleted)] == [True, False, False, False]
    assert [(d.status, d.verified) for d in checked if isinstance(d, RunCompleted)] == [
        ("completed", True),
        ("completed", False),
    ]
    created = fork[0]
    assert isinstance(created, SessionCreated)
    assert created.parent_id is not None
    assert [d.reason for d in fork if isinstance(d, CancelRequested)] == ["fork"]
    assert [d.status for d in fork if isinstance(d, RunCompleted)] == ["cancelled", "completed"]
