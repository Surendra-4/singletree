from __future__ import annotations

import threading

import pytest

from singletree.offloop import off_loop


async def test_work_on_a_few_events_is_done_in_place() -> None:
    assert await off_loop(200, threading.get_ident) == threading.get_ident()


async def test_work_on_many_events_is_done_on_another_thread() -> None:
    assert await off_loop(20_000, threading.get_ident) != threading.get_ident()


@pytest.mark.parametrize("events", [1, 20_000])
async def test_what_the_work_raises_reaches_the_caller(events: int) -> None:
    def broken() -> None:
        raise ValueError("no such thing")

    with pytest.raises(ValueError, match="no such thing"):
        await off_loop(events, broken)
