"""What a tenant used, counted as its events are stored, checked against every store."""

from __future__ import annotations

import asyncio
from datetime import date, timedelta

import pytest

from singletree.events import (
    CancelRequested,
    EventData,
    ModelCompleted,
    RunCompleted,
    RunStarted,
    RunStatus,
    SessionConfig,
    Usage,
    UserMessage,
)
from singletree.protocols import EventStore, SeqConflict, TenantUsage

from .conftest import Backend, message, queued_session

NOTHING = TenantUsage(
    sessions=0,
    runs=0,
    completed=0,
    failed=0,
    cancelled=0,
    stalled=0,
    budget_exhausted=0,
    prompt_tokens=0,
    completion_tokens=0,
)
ALWAYS = {"since": date.min, "until": date.max}


def step(prompt_tokens: int, completion_tokens: int) -> ModelCompleted:
    usage = Usage(prompt_tokens=prompt_tokens, completion_tokens=completion_tokens)
    return ModelCompleted(call_id="c", usage=usage)


def run(status: RunStatus = "completed") -> list[EventData]:
    """A run of two model calls, 30 tokens in and 5 out."""
    total = Usage(prompt_tokens=30, completion_tokens=5)
    return [
        RunStarted(run_id="r"),
        step(10, 2),
        step(20, 3),
        RunCompleted(run_id="r", status=status, usage=total),
    ]


async def used(store: EventStore, tenant_id: str = "tenant_1") -> TenantUsage:
    return await store.read_usage(tenant_id, **ALWAYS)


async def test_runs_and_tokens_are_counted_for_the_tenant_whose_session_it_is(
    backend: Backend,
) -> None:
    store = backend.store
    first = await store.create_session("tenant_1", SessionConfig())
    second = await store.create_session("tenant_1", SessionConfig())
    theirs = await store.create_session("tenant_2", SessionConfig())

    await store.append(first.id, [message(1), *run()])
    await store.append(first.id, [*run("failed"), *run("stalled")])
    await store.append(second.id, [*run("cancelled"), *run("budget_exhausted")])
    await store.append(second.id, [RunStarted(run_id="open"), step(1, 1)])
    await store.append(theirs.id, run())

    assert await used(store) == TenantUsage(
        sessions=2,
        runs=6,
        completed=1,
        failed=1,
        cancelled=1,
        stalled=1,
        budget_exhausted=1,
        prompt_tokens=151,
        completion_tokens=26,
    )
    assert await used(store, "tenant_2") == NOTHING.model_copy(
        update={
            "sessions": 1,
            "runs": 1,
            "completed": 1,
            "prompt_tokens": 30,
            "completion_tokens": 5,
        }
    )
    assert await used(store, "ten_missing") == NOTHING


async def test_what_a_fork_or_an_import_copies_is_not_used_again(backend: Backend) -> None:
    """The run that a fork cuts short closes with the tokens its parent spent on it."""
    store = backend.store
    copied = run()[:2]
    fork = await store.create_session(
        "tenant_1", SessionConfig(), parent_id="ses_parent", forked_at_seq=3, events=copied
    )
    await store.append(fork.id, [CancelRequested(reason="fork")])
    closed = RunCompleted(
        run_id="r", status="cancelled", usage=Usage(prompt_tokens=10, completion_tokens=2)
    )
    await store.append(fork.id, [closed])

    assert await used(store) == NOTHING.model_copy(update={"sessions": 1, "cancelled": 1})


async def test_an_append_that_stores_nothing_counts_nothing(backend: Backend) -> None:
    store = backend.store
    session = await store.create_session("tenant_1", SessionConfig())
    await store.append(session.id, run(), dedupe_key="k")
    before = await used(store)

    await store.append(session.id, run(), dedupe_key="k")
    with pytest.raises(SeqConflict):
        await store.append(session.id, run(), expected_seq=1)

    assert await used(store) == before


async def test_a_deleted_session_leaves_what_it_used(backend: Backend) -> None:
    store = backend.store
    session = await store.create_session("tenant_1", SessionConfig())
    await store.append(session.id, run())
    before = await used(store)

    await store.delete_session(session.id)

    assert before.runs == 1
    assert await used(store) == before


async def test_usage_is_read_for_whole_days_both_ends_included(backend: Backend) -> None:
    store = backend.store
    session = await store.create_session("tenant_1", SessionConfig())
    today, day = session.created_at.date(), timedelta(days=1)

    async def sessions(since: date, until: date) -> int:
        return (await store.read_usage("tenant_1", since=since, until=until)).sessions

    assert await sessions(today, today) == 1
    assert await sessions(today - day, today + day) == 1
    assert await sessions(today - day, today - day) == 0
    assert await sessions(today + day, today + day) == 0


@pytest.mark.parametrize("backend", ["memory", "sqlite"], indirect=True)
async def test_a_day_is_counted_apart_from_the_next(backend: Backend) -> None:
    """In the stores whose clock a test can move."""
    store = backend.store
    session = await store.create_session("tenant_1", SessionConfig())
    first = session.created_at.date()
    await store.append(session.id, run())
    await backend.elapse(86_400)
    await store.append(session.id, [*run("failed"), *run("failed")])
    second = first + timedelta(days=1)

    one = await store.read_usage("tenant_1", since=first, until=first)
    other = await store.read_usage("tenant_1", since=second, until=second)
    both = await store.read_usage("tenant_1", since=first, until=second)

    assert (one.runs, one.completed, one.prompt_tokens) == (1, 1, 30)
    assert (other.runs, other.failed, other.prompt_tokens) == (2, 2, 60)
    assert (both.runs, both.prompt_tokens, both.sessions) == (3, 90, 1)


async def test_sessions_of_one_tenant_that_work_at_once_lose_no_count(backend: Backend) -> None:
    store = backend.store
    sessions = await asyncio.gather(
        *(store.create_session("tenant_1", SessionConfig()) for _ in range(12))
    )

    await asyncio.gather(*(store.append(s.id, run()) for s in sessions for _ in range(3)))

    total = await used(store)
    assert (total.sessions, total.runs, total.completed) == (12, 36, 36)
    assert (total.prompt_tokens, total.completion_tokens) == (36 * 30, 36 * 5)


async def test_idle_sessions_are_those_no_worker_has_or_will_take(backend: Backend) -> None:
    store = backend.store
    idle = await store.create_session("tenant_1", SessionConfig())
    waiting = await queued_session(store)
    assert await store.claim("w1", lease_s=30) == [waiting.id]
    await store.release(waiting.id, "w1", seen_seq=2, waiting=True)
    running = await queued_session(store)
    assert await store.claim("w1", lease_s=30) == [running.id]
    queued = await queued_session(store)
    touched = await store.create_session("tenant_2", SessionConfig())
    (last,) = await store.append(idle.id, [UserMessage(message_id="m", text="hi")])

    later = last.ts + timedelta(days=1)

    assert await store.list_idle_sessions(later, limit=10) == [waiting.id, touched.id, idle.id]
    assert await store.list_idle_sessions(later, limit=1) == [waiting.id]
    assert await store.list_idle_sessions(last.ts, limit=10) == [waiting.id, touched.id]
    assert queued.id not in await store.list_idle_sessions(later, limit=10)
