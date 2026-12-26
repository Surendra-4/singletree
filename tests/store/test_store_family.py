"""`list_family`: the sessions forked from one another, checked against every store."""

from __future__ import annotations

import random

import pytest

from singletree.events import (
    CancelRequested,
    EventData,
    MessageDelivered,
    RunCompleted,
    RunStarted,
    SessionConfig,
    UserMessage,
)
from singletree.protocols import FIRST_MESSAGE_CHARS, EventStore, FamilyMember, RunOutcome

from .conftest import Backend, add_tenants, message

EVERYTHING = 1000

PASSED = RunOutcome(status="completed", verified=True)
UNPROVEN = RunOutcome(status="completed", verified=False)
FAILED = RunOutcome(status="failed", verified=None)


@pytest.fixture
async def backend(backend: Backend) -> Backend:
    await add_tenants(backend.store, "tenant_1", "tenant_2")
    return backend


def delivered(name: str) -> MessageDelivered:
    return MessageDelivered(message_id=message(name).message_id)


def ended(outcome: RunOutcome) -> RunCompleted:
    return RunCompleted(run_id="r", status=outcome.status, verified=outcome.verified)


def answered(name: str, outcome: RunOutcome) -> list[EventData]:
    """A message to an idle session and the run that answers it: four events."""
    return [message(name), RunStarted(run_id="r"), delivered(name), ended(outcome)]


async def fork(
    store: EventStore, parent_id: str, at_seq: int, *later: EventData, tenant_id: str = "tenant_1"
) -> str:
    """A fork as the server makes one: the parent's first `at_seq` events, then its own."""
    copied = [event.data for event in await store.read(parent_id, limit=at_seq)][1:]
    record = await store.create_session(
        tenant_id, SessionConfig(), parent_id=parent_id, forked_at_seq=at_seq, events=copied
    )
    await store.append(record.id, later)
    return record.id


async def root(store: EventStore, *events: EventData, tenant_id: str = "tenant_1") -> str:
    return (await store.create_session(tenant_id, SessionConfig(), events=events)).id


async def ids(store: EventStore, session_id: str, *, limit: int = EVERYTHING) -> list[str]:
    family = await store.list_family("tenant_1", session_id, limit=limit)
    return [member.session.id for member in family]


async def member(store: EventStore, session_id: str) -> FamilyMember:
    family = await store.list_family("tenant_1", session_id, limit=EVERYTHING)
    return next(m for m in family if m.session.id == session_id)


async def told(
    store: EventStore, session_id: str
) -> tuple[str | None, int | None, RunOutcome | None, RunOutcome | None]:
    found = await member(store, session_id)
    return found.first_message, found.first_message_seq, found.first_run, found.left_run


async def test_a_family_is_the_same_whichever_of_its_sessions_is_asked_about(
    backend: Backend,
) -> None:
    """A parent comes before its forks, and the forks of one parent by the point they were
    forked at, then by age."""
    store = backend.store
    first = await root(store, *(message(n) for n in range(5)))
    late = await fork(store, first, 5)
    early = await fork(store, first, 2)
    late_again = await fork(store, first, 5)
    of_early = await fork(store, early, 1)
    of_that = await fork(store, of_early, 1)
    await root(store, message("unrelated"))

    expected = [first, early, late, late_again, of_early, of_that]
    for session_id in expected:
        assert await ids(store, session_id) == expected


async def test_a_session_that_was_never_forked_is_a_family_of_one(backend: Backend) -> None:
    store = backend.store
    alone = await store.create_session("tenant_1", SessionConfig(), title="Alone")

    (only,) = await store.list_family("tenant_1", alone.id, limit=EVERYTHING)

    assert only == FamilyMember(
        session=alone, first_message=None, first_message_seq=None, first_run=None, left_run=None
    )


async def test_a_family_holds_the_records_that_get_session_gives(backend: Backend) -> None:
    store = backend.store
    first = await root(store)
    waiting, running, queued = [await fork(store, first, 1) for _ in range(3)]
    for session_id in (waiting, running):
        await store.append(session_id, [message("go")], wake=True)
        assert await store.claim("w1", lease_s=30) == [session_id]
    await store.release(waiting, "w1", seen_seq=2, waiting=True)
    await store.append(queued, [message("go")], wake=True)

    family = await store.list_family("tenant_1", first, limit=EVERYTHING)

    assert [m.session.status for m in family] == ["idle", "waiting", "running", "queued"]
    for found in family:
        assert found.session == await store.get_session(found.session.id)


async def test_a_family_never_reaches_into_another_tenant(backend: Backend) -> None:
    """The server never makes a fork across tenants. Were there one, neither tenant would
    see the other's session through it."""
    store = backend.store
    mine = await root(store)
    theirs = await fork(store, mine, 1, tenant_id="tenant_2")
    mine_again = await fork(store, theirs, 1)

    assert await ids(store, mine) == [mine]
    assert await ids(store, mine_again) == [mine_again]
    assert await store.list_family("tenant_2", mine, limit=EVERYTHING) == []
    (seen,) = await store.list_family("tenant_2", theirs, limit=EVERYTHING)
    assert seen.session.id == theirs
    assert await ids(store, "ses_missing") == []


async def test_a_record_that_names_another_tenants_session_learns_nothing_of_it(
    backend: Backend,
) -> None:
    store = backend.store
    theirs = await root(store, *answered("secret", PASSED), tenant_id="tenant_2")
    record = await store.create_session(
        "tenant_1", SessionConfig(), parent_id=theirs, forked_at_seq=1, events=answered("a", FAILED)
    )

    assert await told(store, record.id) == ("text a", 2, FAILED, None)


async def test_a_fork_of_a_deleted_session_is_the_root_of_its_own_family(
    backend: Backend,
) -> None:
    store = backend.store
    first = await root(store)
    middle = await fork(store, first, 1)
    kept = await fork(store, first, 1)
    orphan = await fork(store, middle, 1)
    of_orphan = await fork(store, orphan, 1)
    assert await ids(store, first) == [first, middle, kept, orphan, of_orphan]

    await store.delete_session(middle)

    assert await ids(store, first) == [first, kept]
    assert await ids(store, orphan) == [orphan, of_orphan]
    assert await ids(store, of_orphan) == [orphan, of_orphan]
    assert await ids(store, middle) == []


async def test_the_attempts_at_a_message_are_told_by_the_runs_that_answered_them(
    backend: Backend,
) -> None:
    """Not by the last run: every session here may have gone on to something else."""
    store = backend.store
    first = await root(store, *answered("a", PASSED), *answered("b", FAILED))
    silent = await fork(store, first, 9)
    asked = await fork(store, first, 5, message("c"))
    at_work = await fork(store, first, 5, *answered("c", PASSED)[:3])
    went_on = await fork(store, first, 5, *answered("d", UNPROVEN), *answered("e", PASSED))
    of_the_first = await fork(store, first, 1, *answered("f", FAILED))

    assert await told(store, first) == ("text a", 2, PASSED, None)
    assert await told(store, silent) == (None, None, None, None)
    assert await told(store, asked) == ("text c", 6, None, FAILED)
    assert await told(store, at_work) == ("text c", 6, None, FAILED)
    assert await told(store, went_on) == ("text d", 6, UNPROVEN, FAILED)
    assert await told(store, of_the_first) == ("text f", 2, FAILED, PASSED)

    await store.delete_session(first)

    assert await told(store, went_on) == ("text d", 6, UNPROVEN, None)


@pytest.mark.parametrize("at_once", [True, False])
async def test_the_end_of_the_run_a_fork_cut_short_answers_no_message(
    backend: Backend, at_once: bool
) -> None:
    """A fork from the middle of a run has that run closed as cancelled. A message that is
    posted at once comes before that in the log, and is answered by the run after it."""
    store = backend.store
    first = await root(store, *answered("a", PASSED))
    closed = ended(RunOutcome(status="cancelled", verified=None))
    asked, *run = answered("b", UNPROVEN)
    begun = [asked, closed] if at_once else [closed, asked]
    cut = await fork(store, first, 4, CancelRequested(reason="fork"), *begun)
    seq = 6 if at_once else 7
    of_cut = await fork(store, cut, seq - 1, message("c"))

    assert await told(store, cut) == ("text b", seq, None, None)
    assert await told(store, of_cut) == ("text c", seq, None, None)

    await store.append(cut, run)

    assert await told(store, cut) == ("text b", seq, UNPROVEN, None)
    assert await told(store, of_cut) == ("text c", seq, None, UNPROVEN)


async def test_a_message_that_waited_for_a_run_was_not_answered_by_it(backend: Backend) -> None:
    """Two messages come while a run is at work. It takes the second in and ends, and the
    first is answered by the run after it."""
    store = backend.store
    first = await root(
        store,
        *answered("a", PASSED)[:3],
        message("waits"),
        message("steers"),
        delivered("steers"),
        ended(PASSED),
        RunStarted(run_id="r"),
        delivered("waits"),
        ended(FAILED),
    )
    before_both = await fork(store, first, 4, CancelRequested(reason="fork"))
    between = await fork(store, first, 5, CancelRequested(reason="fork"))

    assert await told(store, before_both) == (None, None, None, FAILED)
    assert await told(store, between) == (None, None, None, PASSED)


async def test_a_delivery_counts_for_its_own_message_only(backend: Backend) -> None:
    """Neither for one with the same id that came later, as in a copied log, nor for another.
    An imported log can hold an id of any length."""
    store = backend.store
    long_id = "".join(random.Random(1).choices("0123456789abcdef", k=20_000))
    first = await root(store, *answered("a", PASSED))
    repeated = await fork(store, first, 5, message("a"), delivered("b"), ended(FAILED))
    long = await root(
        store,
        UserMessage(message_id=long_id, text="hi"),
        MessageDelivered(message_id=long_id[:-1]),
        ended(FAILED),
        MessageDelivered(message_id=long_id),
        ended(PASSED),
    )

    assert await told(store, repeated) == ("text a", 6, None, None)
    assert await told(store, long) == ("hi", 2, PASSED, None)


async def test_the_first_message_of_a_family_member_is_cut(backend: Backend) -> None:
    """By characters, whatever their size in bytes, and with nothing added."""
    store = backend.store
    text = "🌳é" * FIRST_MESSAGE_CHARS
    long = await root(store, UserMessage(message_id="m1", text=text))
    fits = await root(store, UserMessage(message_id="m1", text=text[:FIRST_MESSAGE_CHARS]))

    assert (await member(store, long)).first_message == text[:FIRST_MESSAGE_CHARS]
    assert (await member(store, fits)).first_message == text[:FIRST_MESSAGE_CHARS]


async def test_a_limit_keeps_the_sessions_nearest_to_the_root(backend: Backend) -> None:
    """Whatever the shape of the tree: every answer is the beginning of the whole one, and in
    it no session comes before its parent or before one that is fewer forks from the root."""
    store = backend.store
    shape = random.Random(7)
    sessions = [await root(store, *(message(n) for n in range(4)))]
    depth = {sessions[0]: 0}
    for _ in range(40):
        parent = shape.choice(sessions)
        sessions.append(await fork(store, parent, shape.randint(1, 5)))
        depth[sessions[-1]] = depth[parent] + 1

    family = await store.list_family("tenant_1", sessions[-1], limit=EVERYTHING)

    assert {m.session.id for m in family} == set(sessions)
    order = [
        (depth[m.session.id], m.session.forked_at_seq or 0, m.session.created_at) for m in family
    ]
    assert order == sorted(order)
    for limit in (0, 1, 2, 7, 40, 41):
        assert await store.list_family("tenant_1", sessions[-1], limit=limit) == family[:limit]
