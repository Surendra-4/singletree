"""Ids: unique, prefixed, and ordered by the millisecond they were made in."""

from __future__ import annotations

from itertools import count
from types import SimpleNamespace

import pytest

from singletree import ids


def test_ids_are_unique_prefixed_and_sort_by_creation_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    milliseconds = count(1_700_000_000_000)
    clock = SimpleNamespace(time_ns=lambda: next(milliseconds) * 1_000_000)
    monkeypatch.setattr(ids, "time", clock)

    made = [ids.new_id("ses") for _ in range(50)]

    assert len(set(made)) == 50
    assert all(made_id.startswith("ses_") and len(made_id) == 30 for made_id in made)
    assert made == sorted(made)
