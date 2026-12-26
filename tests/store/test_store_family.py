"""`list_family`: the sessions forked from one another, checked against every store."""

from __future__ import annotations

import random

from singletree.events import EventData, RunCompleted, RunStarted, SessionConfig, UserMessage
from singletree.protocols import FIRST_MESSAGE_CHARS, EventStore, FamilyMember, LastRun

from .conftest import Backend, message

EVERYTHING = 1000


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

    assert only == FamilyMember(session=alone, first_message=None, last_run=None)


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


async def test_only_what_happened_after_the_fork_point_is_told_of_a_fork(
    backend: Backend,
) -> None:
    store = backend.store
    log: list[EventData] = [
        UserMessage(message_id="m1", text="the parent's question"),
        RunStarted(run_id="r1"),
        RunCompleted(run_id="r1", status="completed", verified=True),
        UserMessage(message_id="m2", text="its second question"),
        RunCompleted(run_id="r2", status="failed"),
    ]
    first = await root(store, *log)
    silent = await fork(store, first, 5)
    asked = await fork(store, first, 4, UserMessage(message_id="m3", text="another question"))
    answered = await fork(
        store,
        asked,
        5,
        RunCompleted(run_id="r3", status="cancelled"),
        UserMessage(message_id="m4", text="once more"),
        RunCompleted(run_id="r4", status="completed", verified=False),
        UserMessage(message_id="m5", text="thanks"),
    )

    async def told(session_id: str) -> tuple[str | None, LastRun | None]:
        found = await member(store, session_id)
        return found.first_message, found.last_run

    assert await told(first) == ("the parent's question", LastRun(status="failed", verified=None))
    assert await told(silent) == (None, None)
    assert await told(asked) == ("another question", None)
    assert await told(answered) == ("once more", LastRun(status="completed", verified=False))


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
