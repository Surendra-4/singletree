"""What the stores add to a tenant's usage when they store events.

Only events that `append` stores are counted. The events a session is created with are a copy: a
fork has those of its parent, an import those of a session that may have run anywhere.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from datetime import date, timedelta
from typing import NamedTuple

from singletree.events import (
    EventData,
    ModelCompleted,
    ModelFailed,
    RunCompleted,
    RunStarted,
    Usage,
)


class Counts(NamedTuple):
    """One field per column of `tenant_usage`, in their order there."""

    sessions: int = 0
    runs: int = 0
    completed: int = 0
    failed: int = 0
    cancelled: int = 0
    stalled: int = 0
    budget_exhausted: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0


def first_of(last: date, days: int) -> date:
    """The first of the `days` days that end with `last`."""
    return last - timedelta(days=days - 1)


def counts_of(events: Sequence[EventData]) -> Counts | None:
    """What these events add, or None for the many that add nothing.

    Tokens are taken from the model calls, not from the sum in `run.completed`: the run that a
    fork cuts short closes with the tokens its parent spent on it."""
    counts: Counter[str] = Counter()
    for data in events:
        match data:
            case RunStarted():
                counts["runs"] += 1
            case RunCompleted(status=status):
                counts[status] += 1
            case ModelCompleted(usage=usage) | ModelFailed(usage=Usage() as usage):
                counts["prompt_tokens"] += usage.prompt_tokens
                counts["completion_tokens"] += usage.completion_tokens
    return Counts(**counts) if counts else None
