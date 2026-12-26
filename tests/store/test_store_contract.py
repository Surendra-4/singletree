"""What `EventStore` promises, checked against every implementation."""

from __future__ import annotations

import asyncio

import pytest

from singletree.events import (
    Check,
    ErrorInfo,
    EventData,
    GuardIntervened,
    ModelCompleted,
    ProposedCall,
    Ref,
    RunCompleted,
    RunStarted,
    SessionConfig,
    SessionCreated,
    Timing,
    ToolCall,
    ToolCompleted,
    ToolRequested,
    Usage,
    UserMessage,
)
from singletree.protocols import EventStore, LeaseLost, NotFound, SeqConflict

from .conftest import Backend, message, new_session, queued_session

LEASE_S = 30.0  # long enough to stay live for a whole test
SHORT_LEASE_S = 0.02  # short enough to let pass
PAST_SHORT_LEASE_S = 0.03


async def status(store: EventStore, session_id: str) -> str:
    record = await store.get_session(session_id)
    assert record is not None
    return record.status


# ---------------------------------------------------------------------------- tenants and keys


async def test_tenant_can_be_read_back(backend: Backend) -> None:
    store = backend.store
    tenant = await store.create_tenant("acme")

    assert tenant.name == "acme"
    assert await store.get_tenant(tenant.id) == tenant
    assert await store.get_tenant("ten_missing") is None


async def test_tenant_is_found_by_name_oldest_first(backend: Backend) -> None:
    store = backend.store
    first = await store.create_tenant("local")
    await store.create_tenant("local")
    other = await store.create_tenant("other")

    assert await store.get_tenant_by_name("local") == first
    assert await store.get_tenant_by_name("other") == other
    assert await store.get_tenant_by_name("missing") is None


async def test_api_key_resolves_by_its_secret_only(backend: Backend) -> None:
    store = backend.store
    tenant = await store.create_tenant("acme")
    key, secret = await store.create_api_key(tenant.id, label="laptop")

    assert (key.tenant_id, key.label, key.prefix) == (tenant.id, "laptop", secret[:10])
    found = await store.resolve_api_key(secret)
    assert found is not None
    assert found == key.model_copy(update={"last_used_on": found.last_used_on})
    assert await store.resolve_api_key(secret + "x") is None
    assert await store.resolve_api_key(key.prefix) is None


async def test_api_key_secret_is_never_stored(backend: Backend) -> None:
    store = backend.store
    tenant = await store.create_tenant("acme")
    key, secret = await store.create_api_key(tenant.id)

    stored = await backend.dump()
    assert key.id in stored
    assert secret not in stored
    assert secret.removeprefix(key.prefix) not in stored
    assert secret not in key.model_dump_json()


async def test_api_key_needs_an_existing_tenant(backend: Backend) -> None:
    with pytest.raises(NotFound):
        await backend.store.create_api_key("ten_missing")


async def test_revoked_api_key_stops_resolving(backend: Backend) -> None:
    store = backend.store
    tenant = await store.create_tenant("acme")
    revoked, revoked_secret = await store.create_api_key(tenant.id)
    kept, kept_secret = await store.create_api_key(tenant.id)

    await store.revoke_api_key(revoked.id)

    assert await store.resolve_api_key(revoked_secret) is None
    found = await store.resolve_api_key(kept_secret)
    assert found is not None
    assert found.id == kept.id
    assert await store.list_api_keys(tenant.id) == [found]


async def test_revoking_a_key_that_does_not_exist_is_an_error(backend: Backend) -> None:
    store = backend.store
    tenant = await store.create_tenant("acme")
    key, _ = await store.create_api_key(tenant.id)
    await store.revoke_api_key(key.id)

    for missing in ("key_missing", key.id):
        with pytest.raises(NotFound, match=missing):
            await store.revoke_api_key(missing)


async def test_api_keys_are_listed_per_tenant_oldest_first(backend: Backend) -> None:
    store = backend.store
    tenant = await store.create_tenant("acme")
    other = await store.create_tenant("other")
    first, _ = await store.create_api_key(tenant.id, label="laptop")
    await store.create_api_key(other.id, label="theirs")
    second, _ = await store.create_api_key(tenant.id)

    assert await store.list_api_keys(tenant.id) == [first, second]
    assert await store.list_api_keys("ten_missing") == []


# ---------------------------------------------------------------------------- sessions


async def test_new_session_log_starts_with_session_created(backend: Backend) -> None:
    store = backend.store
    tenant = await store.create_tenant("acme")
    config = SessionConfig(model="small", system_prompt="Be brief.", tools=("run",), seed=7)

    session = await store.create_session(tenant.id, config, title="First")

    assert (session.tenant_id, session.title, session.config) == (tenant.id, "First", config)
    assert (session.status, session.head_seq) == ("idle", 1)
    assert (session.parent_id, session.forked_at_seq) == (None, None)
    assert session.created_at == session.updated_at
    assert await store.get_session(session.id) == session
    (created,) = await store.read(session.id)
    assert (created.session_id, created.seq, created.ts) == (session.id, 1, session.created_at)
    assert created.data == SessionCreated(config=config)


async def test_session_can_be_created_with_its_first_events(backend: Backend) -> None:
    store = backend.store
    parent = await new_session(store)
    copied: list[EventData] = [message("a"), RunStarted(run_id="r1"), message("b")]

    fork = await store.create_session(
        parent.tenant_id, SessionConfig(), parent_id=parent.id, forked_at_seq=4, events=copied
    )

    assert (fork.parent_id, fork.forked_at_seq) == (parent.id, 4)
    assert (fork.status, fork.head_seq) == ("idle", 4)
    log = await store.read(fork.id)
    assert [event.seq for event in log] == [1, 2, 3, 4]
    assert log[0].data == SessionCreated(
        config=SessionConfig(), parent_id=parent.id, forked_at_seq=4
    )
    assert [event.data for event in log[1:]] == copied


async def test_session_can_be_created_with_a_log_of_thousands_of_events(backend: Backend) -> None:
    """What a fork or an import of a long session asks of the store, in one call."""
    store = backend.store
    copied: list[EventData] = [message(n) for n in range(3000)]

    tenant = await store.create_tenant("acme")

    session = await store.create_session(tenant.id, SessionConfig(), events=copied)

    assert session.head_seq == 3001
    assert [event.seq for event in await store.read(session.id, after_seq=2998)] == [
        2999,
        3000,
        3001,
    ]
    assert [event.data for event in await store.read(session.id, after_seq=1)] == copied


async def test_get_session_hides_other_tenants_sessions(backend: Backend) -> None:
    store = backend.store
    session = await new_session(store)
    other = await store.create_tenant("other")

    assert await store.get_session(session.id, tenant_id=session.tenant_id) == session
    assert await store.get_session(session.id, tenant_id=other.id) is None
    assert await store.get_session("ses_missing") is None
    assert await store.get_session("ses_missing", tenant_id=other.id) is None


async def test_list_sessions_is_newest_first_and_tenant_scoped(backend: Backend) -> None:
    store = backend.store
    tenant = await store.create_tenant("acme")
    created = []
    for _ in range(5):
        created.append(await store.create_session(tenant.id, SessionConfig()))
        await asyncio.sleep(0.002)  # ids order by the millisecond they were made in
    stranger = await new_session(store)

    listed = await store.list_sessions(tenant.id)

    assert listed == created[::-1]
    assert await store.list_sessions(stranger.tenant_id) == [stranger]
    assert await store.list_sessions("ten_missing") == []


async def test_list_sessions_pages_with_before(backend: Backend) -> None:
    store = backend.store
    tenant = await store.create_tenant("acme")
    for _ in range(5):
        await store.create_session(tenant.id, SessionConfig())
        await asyncio.sleep(0.002)
    everything = await store.list_sessions(tenant.id)

    first = await store.list_sessions(tenant.id, limit=2)
    second = await store.list_sessions(tenant.id, limit=2, before=first[-1].id)
    third = await store.list_sessions(tenant.id, limit=2, before=second[-1].id)

    assert first + second + third == everything
    assert len(third) == 1
    assert await store.list_sessions(tenant.id, before=third[-1].id) == []


async def test_deleted_session_is_gone_with_its_events(backend: Backend) -> None:
    store = backend.store
    session = await queued_session(store)
    kept = await new_session(store, tenant_id=session.tenant_id)
    await store.append(session.id, [message("only-in-deleted")], dedupe_key="k")
    assert "only-in-deleted" in await backend.dump()

    assert await store.delete_session(session.id) is True
    assert await store.delete_session(session.id) is False

    assert "only-in-deleted" not in await backend.dump()
    assert await store.get_session(session.id) is None
    assert await store.list_sessions(session.tenant_id) == [kept]
    assert await store.claim("w1", lease_s=LEASE_S) == []
    assert await store.count_active(session.tenant_id) == 0
    with pytest.raises(NotFound):
        await store.read(session.id)
    with pytest.raises(NotFound):
        await store.append(session.id, [message("late")])


async def test_set_title(backend: Backend) -> None:
    store = backend.store
    session = await new_session(store)

    await store.set_title(session.id, "Renamed")

    renamed = await store.get_session(session.id)
    assert renamed is not None
    assert renamed.title == "Renamed"
    with pytest.raises(NotFound):
        await store.set_title("ses_missing", "x")


# ---------------------------------------------------------------------------- the log


async def test_append_numbers_events_without_gaps(backend: Backend) -> None:
    store = backend.store
    session = await new_session(store)

    first = await store.append(session.id, [message(1), message(2)])
    second = await store.append(session.id, [message(3)])

    assert [event.seq for event in first + second] == [2, 3, 4]
    assert [event.data for event in first + second] == [message(1), message(2), message(3)]
    assert all(event.session_id == session.id for event in first + second)
    assert first[0].ts == first[1].ts <= second[0].ts
    assert await store.read(session.id, after_seq=1) == first + second
    record = await store.get_session(session.id)
    assert record is not None
    assert (record.head_seq, record.updated_at) == (4, second[0].ts)
    assert record.created_at == session.created_at


async def test_append_of_nothing_stores_nothing(backend: Backend) -> None:
    store = backend.store
    session = await new_session(store)

    assert await store.append(session.id, [], dedupe_key="k") == []
    assert await store.append(session.id, [], dedupe_key="k") == []

    assert [event.seq for event in await store.read(session.id)] == [1]


async def test_read_pages_through_the_log(backend: Backend) -> None:
    store = backend.store
    session = await new_session(store)
    await store.append(session.id, [message(n) for n in range(2, 7)])

    assert [e.seq for e in await store.read(session.id)] == [1, 2, 3, 4, 5, 6]
    assert [e.seq for e in await store.read(session.id, after_seq=3)] == [4, 5, 6]
    assert [e.seq for e in await store.read(session.id, after_seq=1, limit=2)] == [2, 3]
    assert await store.read(session.id, limit=0) == []
    assert await store.read(session.id, after_seq=6) == []
    with pytest.raises(NotFound):
        await store.read("ses_missing")


async def test_events_read_back_exactly_as_written(backend: Backend) -> None:
    store = backend.store
    session = await new_session(store)
    call = ToolCall(
        call_id="t1",
        name="write_file",
        args={"path": "src/é.py", "n": 3, "ratio": 0.1, "nested": {"z": [1, 2.5, None, True]}},
    )
    written: list[EventData] = [
        UserMessage(
            message_id="m1",
            text='quotes " and \\ and\nnewlines and 😀',
            delivery="interrupt",
            checks=(Check(name="tests", command="pytest -q", timeout_s=5),),
        ),
        ModelCompleted(
            call_id="c1",
            text="ok",
            calls=(ProposedCall(call=call, repairs=("trailing comma",)),),
            usage=Usage(prompt_tokens=10, completion_tokens=2, cached_tokens=8),
            timing=Timing(queue_ms=1.5, ttft_ms=12.25, total_ms=40),
            slot=3,
            cache="hit",
        ),
        ToolCompleted(
            call_id="t1",
            ok=False,
            error=ErrorInfo(kind="timeout", message="took too long", retryable=True),
            refs=(Ref(kind="file", value="src/é.py"),),
        ),
        GuardIntervened(kind="stall", note="try something else", detail={"zeta": 1, "alpha": [2]}),
        RunCompleted(run_id="r1", status="completed", verified=None),
    ]

    stored = await store.append(session.id, written)

    assert [event.data for event in stored] == written
    assert await store.read(session.id, after_seq=1) == stored


async def test_text_with_a_nul_character_can_be_stored(backend: Backend) -> None:
    store = backend.store
    session = await new_session(store)
    output = ToolCompleted(call_id="t1", ok=True, output="binary \x00 output")

    stored = await store.append(session.id, [output], dedupe_key="k")
    await store.set_title(session.id, "nul \x00 title")

    # PostgreSQL cannot hold U+0000 and stores U+FFFD in its place.
    assert stored[0].data in (output, output.model_copy(update={"output": "binary \ufffd output"}))
    assert await store.read(session.id, after_seq=1) == stored
    assert await store.append(session.id, [output], dedupe_key="k") == stored
    record = await store.get_session(session.id)
    assert record is not None
    assert record.title in ("nul \x00 title", "nul \ufffd title")


async def test_append_returns_the_keys_of_a_json_object_in_the_order_a_read_returns_them(
    backend: Backend,
) -> None:
    """The arguments of a tool call are shown to the model again, in the order the engine holds
    them. That order must not depend on whether the engine has just stored the call or has
    read it back, and PostgreSQL does not keep the order in which keys were written."""
    store = backend.store
    session = await new_session(store)
    call = ToolCall(
        call_id="c1",
        name="write_file",
        args={"content": "x", "path": "a.txt", "nested": {"zeta": 1, "é": 2, "b": 3}},
    )

    stored = await store.append(session.id, [ToolRequested(call=call)])

    read = await store.read(session.id, after_seq=1)
    assert [event.model_dump_json() for event in stored] == [
        event.model_dump_json() for event in read
    ]


async def test_append_to_a_missing_session_fails(backend: Backend) -> None:
    with pytest.raises(NotFound):
        await backend.store.append("ses_missing", [message(1)])


async def test_expected_seq_must_equal_the_head(backend: Backend) -> None:
    store = backend.store
    session = await new_session(store)

    stored = await store.append(session.id, [message(1)], expected_seq=1)
    with pytest.raises(SeqConflict) as conflict:
        await store.append(session.id, [message(2)], expected_seq=1, wake=True)
    with pytest.raises(SeqConflict):
        await store.append(session.id, [message(2)], expected_seq=3)

    assert conflict.value.head_seq == 2
    assert await store.read(session.id, after_seq=1) == stored
    assert await status(store, session.id) == "idle"


async def test_writer_must_hold_the_lease(backend: Backend) -> None:
    store = backend.store
    session = await queued_session(store)

    with pytest.raises(LeaseLost):
        await store.append(session.id, [message("unleased")], writer="w1")
    assert await store.claim("w1", lease_s=LEASE_S) == [session.id]
    with pytest.raises(LeaseLost):
        await store.append(session.id, [message("other")], writer="w2")
    stored = await store.append(session.id, [message("owner")], writer="w1", expected_seq=2)

    assert [event.seq for event in stored] == [3]
    assert [event.seq for event in await store.read(session.id)] == [1, 2, 3]


async def test_writer_with_an_expired_lease_is_refused(backend: Backend) -> None:
    store = backend.store
    session = await queued_session(store)
    await store.claim("w1", lease_s=SHORT_LEASE_S)

    await backend.elapse(PAST_SHORT_LEASE_S)

    with pytest.raises(LeaseLost):
        await store.append(session.id, [message("too late")], writer="w1")
    assert [event.seq for event in await store.read(session.id)] == [1, 2]


async def test_append_without_writer_ignores_the_lease(backend: Backend) -> None:
    store = backend.store
    session = await queued_session(store)
    await store.claim("w1", lease_s=LEASE_S)

    stored = await store.append(session.id, [message("from the api")], wake=True)

    assert [event.seq for event in stored] == [3]


async def test_only_wake_queues_a_session(backend: Backend) -> None:
    store = backend.store
    session = await new_session(store)

    await store.append(session.id, [message("quiet")])
    assert await status(store, session.id) == "idle"
    assert await store.claim("w1", lease_s=LEASE_S) == []

    await store.append(session.id, [message("loud")], wake=True)
    assert await status(store, session.id) == "queued"
    assert await store.claim("w1", lease_s=LEASE_S) == [session.id]


async def test_dedupe_key_makes_a_retry_return_the_first_append(backend: Backend) -> None:
    store = backend.store
    session = await new_session(store)
    other = await new_session(store)

    first = await store.append(session.id, [message(1), message(2)], wake=True, dedupe_key="k1")
    retry = await store.append(session.id, [message(1), message(2)], wake=True, dedupe_key="k1")
    stale_retry = await store.append(session.id, [message(1)], expected_seq=1, dedupe_key="k1")
    different_key = await store.append(session.id, [message(1)], dedupe_key="k2")
    different_session = await store.append(other.id, [message(1)], dedupe_key="k1")

    assert retry == first
    assert stale_retry == first
    assert [event.seq for event in different_key] == [4]
    assert [event.seq for event in different_session] == [2]
    assert [event.seq for event in await store.read(session.id)] == [1, 2, 3, 4]


# ---------------------------------------------------------------------------- the work queue


async def test_claim_leases_a_queued_session_to_one_worker(backend: Backend) -> None:
    store = backend.store
    session = await queued_session(store)
    idle = await new_session(store)

    assert await store.claim("w1", lease_s=LEASE_S, limit=5) == [session.id]
    assert await store.claim("w2", lease_s=LEASE_S, limit=5) == []
    assert await store.claim("w1", lease_s=LEASE_S, limit=5) == []
    assert await status(store, session.id) == "running"
    assert await status(store, idle.id) == "idle"


async def test_claim_takes_at_most_limit_sessions_longest_waiting_first(backend: Backend) -> None:
    store = backend.store
    sessions = [await new_session(store) for _ in range(4)]
    woken = [sessions[2], sessions[0], sessions[3], sessions[1]]
    for session in woken:
        await store.append(session.id, [message("go")], wake=True)

    assert await store.claim("w1", lease_s=LEASE_S, limit=0) == []
    assert await store.claim("w1", lease_s=LEASE_S) == [woken[0].id]
    assert await store.claim("w2", lease_s=LEASE_S, limit=2) == [woken[1].id, woken[2].id]
    assert await store.claim("w3", lease_s=LEASE_S, limit=2) == [woken[3].id]


async def test_expired_lease_lets_another_worker_take_over(backend: Backend) -> None:
    store = backend.store
    session = await queued_session(store)
    await store.claim("w1", lease_s=SHORT_LEASE_S)

    await backend.elapse(PAST_SHORT_LEASE_S)

    assert await status(store, session.id) == "queued"
    assert await store.claim("w2", lease_s=LEASE_S) == [session.id]
    assert await store.heartbeat(session.id, "w1", lease_s=LEASE_S) is False
    await store.release(session.id, "w1", seen_seq=2)
    assert await status(store, session.id) == "running"
    assert await store.heartbeat(session.id, "w2", lease_s=LEASE_S) is True


async def test_heartbeat_extends_the_lease(backend: Backend) -> None:
    store = backend.store
    session = await queued_session(store)
    await store.claim("w1", lease_s=SHORT_LEASE_S)

    assert await store.heartbeat(session.id, "w1", lease_s=LEASE_S) is True
    await backend.elapse(PAST_SHORT_LEASE_S)

    assert await status(store, session.id) == "running"
    assert await store.claim("w2", lease_s=LEASE_S) == []
    await store.append(session.id, [message("still mine")], writer="w1")


async def test_heartbeat_reports_a_lease_that_is_not_held(backend: Backend) -> None:
    store = backend.store
    session = await queued_session(store)

    assert await store.heartbeat(session.id, "w1", lease_s=LEASE_S) is False
    assert await store.heartbeat("ses_missing", "w1", lease_s=LEASE_S) is False
    await store.claim("w1", lease_s=LEASE_S)
    assert await store.heartbeat(session.id, "w2", lease_s=LEASE_S) is False


async def test_release_makes_a_finished_session_idle(backend: Backend) -> None:
    store = backend.store
    session = await queued_session(store)
    await store.claim("w1", lease_s=LEASE_S)
    await store.append(session.id, [RunStarted(run_id="r1")], writer="w1")

    await store.release(session.id, "w1", seen_seq=3)

    assert await status(store, session.id) == "idle"
    assert await store.claim("w2", lease_s=LEASE_S) == []
    with pytest.raises(LeaseLost):
        await store.append(session.id, [message("after release")], writer="w1")


async def test_release_keeps_a_session_queued_when_input_arrived_late(backend: Backend) -> None:
    store = backend.store
    session = await queued_session(store)
    await store.claim("w1", lease_s=LEASE_S)
    await store.append(session.id, [message("late")], wake=True)

    await store.release(session.id, "w1", seen_seq=2, waiting=True)

    assert await status(store, session.id) == "queued"
    assert await store.claim("w2", lease_s=LEASE_S) == [session.id]


async def test_release_with_seen_seq_zero_hands_the_session_to_another_worker(
    backend: Backend,
) -> None:
    store = backend.store
    session = await queued_session(store)
    await store.claim("w1", lease_s=LEASE_S)

    await store.release(session.id, "w1", seen_seq=0)

    assert await store.claim("w2", lease_s=LEASE_S) == [session.id]


async def test_release_can_leave_a_session_waiting_for_a_person(backend: Backend) -> None:
    store = backend.store
    session = await queued_session(store)
    await store.claim("w1", lease_s=LEASE_S)

    await store.release(session.id, "w1", seen_seq=2, waiting=True)
    assert await status(store, session.id) == "waiting"
    assert await store.claim("w2", lease_s=LEASE_S) == []

    await store.append(session.id, [message("approved")], wake=True)
    assert await status(store, session.id) == "queued"
    assert await store.claim("w2", lease_s=LEASE_S) == [session.id]
    await store.release(session.id, "w2", seen_seq=3)
    assert await status(store, session.id) == "idle"


async def test_release_by_a_worker_without_the_lease_changes_nothing(backend: Backend) -> None:
    store = backend.store
    session = await queued_session(store)

    await store.release(session.id, "w1", seen_seq=2)
    await store.release("ses_missing", "w1", seen_seq=0)
    assert await status(store, session.id) == "queued"

    await store.claim("w1", lease_s=LEASE_S)
    await store.release(session.id, "w2", seen_seq=2)
    assert await status(store, session.id) == "running"


async def test_count_active_counts_a_tenants_queued_and_running_sessions(
    backend: Backend,
) -> None:
    store = backend.store
    tenant = await store.create_tenant("acme")
    waiting = await queued_session(store, tenant_id=tenant.id)
    await store.claim("w1", lease_s=LEASE_S)
    await store.release(waiting.id, "w1", seen_seq=2, waiting=True)
    running = await queued_session(store, tenant_id=tenant.id)
    await store.claim("w1", lease_s=LEASE_S)
    await queued_session(store, tenant_id=tenant.id)
    await new_session(store, tenant_id=tenant.id)
    await queued_session(store)

    assert await store.count_active(tenant.id) == 2
    assert await store.count_active("ten_missing") == 0

    await store.release(running.id, "w1", seen_seq=2)
    assert await store.count_active(tenant.id) == 1


async def test_count_sessions_counts_a_tenants_sessions_in_any_state(backend: Backend) -> None:
    store = backend.store
    tenant = await store.create_tenant("acme")
    idle = await new_session(store, tenant_id=tenant.id)
    await queued_session(store, tenant_id=tenant.id)
    await queued_session(store, tenant_id=tenant.id)
    assert len(await store.claim("w1", lease_s=LEASE_S, limit=1)) == 1  # one running, one queued
    await new_session(store)

    assert await store.count_sessions(tenant.id) == 3
    assert await store.count_sessions("ten_missing") == 0

    await store.delete_session(idle.id)
    assert await store.count_sessions(tenant.id) == 2
