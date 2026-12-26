"""Deleting tenants, and the sessions nobody has used for longer than the retention."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from datetime import UTC, date, datetime, timedelta

import pytest

from singletree import deletion
from singletree.events import SessionConfig, UserMessage
from singletree.protocols import NotFound, SandboxUnavailable
from singletree.store.memory import MemoryStore

from .fakes import FakeSandboxes
from .harness import api_config, launch

DAY = timedelta(days=1)
LONG_AGO = datetime(2026, 1, 1, tzinfo=UTC)


class DatedStore(MemoryStore):
    """A store whose clock stands where a test puts it."""

    def __init__(self) -> None:
        self.at = LONG_AGO
        super().__init__(now=lambda: self.at)

    async def session(self, at: datetime, tenant_id: str | None = None) -> str:
        self.at = at
        return (await self.create_session(tenant_id or await self.home(), SessionConfig())).id

    async def sessions(self, tenant_id: str | None = None) -> set[str]:
        listed = await self.list_sessions(tenant_id or await self.home(), limit=1000)
        return {session.id for session in listed}

    async def home(self) -> str:
        """The tenant of every session a test names no tenant for."""
        tenant = await self.get_tenant_by_name("home") or await self.create_tenant("home")
        return tenant.id


class StuckSandboxes(FakeSandboxes):
    """A provider that cannot remove the sandboxes named in `stuck`."""

    def __init__(self, *stuck: str) -> None:
        super().__init__()
        self.stuck = set(stuck)

    async def destroy(self, session_id: str) -> None:
        if session_id in self.stuck:
            raise SandboxUnavailable("the daemon does not answer")
        await super().destroy(session_id)


@pytest.fixture(autouse=True)
def no_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(deletion, "_PAUSE_S", 0)


# ---- a tenant


async def test_deleting_a_tenant_takes_its_keys_sessions_and_files(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(deletion, "_PAGE", 2)
    store, sandboxes = DatedStore(), FakeSandboxes()
    gone, kept = await store.create_tenant("gone"), await store.create_tenant("kept")
    secrets = [(await store.create_api_key(gone.id))[1] for _ in range(2)]
    theirs = [await store.session(LONG_AGO, gone.id) for _ in range(5)]
    other = await store.session(LONG_AGO, kept.id)

    deleted = await deletion.delete_tenant(store, sandboxes, gone.id)

    assert deleted == (5, 2)
    assert sorted(sandboxes.destroyed) == sorted(theirs)
    assert await store.list_tenants() == [kept]
    assert await store.sessions(gone.id) == set()
    assert await store.sessions(kept.id) == {other}
    assert [await store.resolve_api_key(secret) for secret in secrets] == [None, None]
    assert (await store.read_usage(gone.id, since=date.min, until=date.max)).sessions == 0


async def test_a_deletion_that_failed_half_way_shuts_the_tenant_out_and_can_be_repeated() -> None:
    store = DatedStore()
    tenant = await store.create_tenant("gone")
    _, secret = await store.create_api_key(tenant.id)
    first, second = [await store.session(LONG_AGO, tenant.id) for _ in range(2)]
    sandboxes = StuckSandboxes(first)

    with pytest.raises(SandboxUnavailable):
        await deletion.delete_tenant(store, sandboxes, tenant.id)

    assert await store.resolve_api_key(secret) is None
    assert await store.get_tenant(tenant.id) == tenant
    assert await store.sessions(tenant.id) == set()
    assert first in await store.list_deleted_sessions(tenant.id)

    sandboxes.stuck.clear()
    await deletion.delete_tenant(store, sandboxes, tenant.id)

    assert await store.get_tenant(tenant.id) is None
    assert await store.list_deleted_sessions() == []
    assert set(sandboxes.destroyed) == {first, second}


async def test_a_session_whose_files_cannot_be_removed_is_gone_and_its_files_go_later(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """For its user it is deleted. The next sweep of any process removes what is left."""
    monkeypatch.setattr(deletion, "_SWEEP_EVERY_S", 0.001)
    store = DatedStore()
    stuck, kept = await store.session(LONG_AGO), await store.session(LONG_AGO)
    sandboxes = StuckSandboxes(stuck)

    await deletion.delete_session(store, sandboxes, stuck)

    assert await store.sessions() == {kept}
    assert await store.list_deleted_sessions() == [stuck]
    assert "could not remove the files of a deleted session" in caplog.text

    sweep = asyncio.create_task(deletion.sweep(store, sandboxes, retention_days=None))
    await asyncio.sleep(0.01)
    assert await store.list_deleted_sessions() == [stuck]
    sandboxes.stuck.clear()
    for _ in range(1000):
        await asyncio.sleep(0.001)
        if not await store.list_deleted_sessions():
            break
    sweep.cancel()
    await asyncio.wait({sweep})

    assert sandboxes.destroyed == [stuck]
    assert await store.list_deleted_sessions() == []
    assert await store.sessions() == {kept}


# ---- idle sessions


async def test_only_sessions_idle_for_longer_than_the_cutoff_are_deleted() -> None:
    store, sandboxes = DatedStore(), FakeSandboxes()
    old = await store.session(LONG_AGO)
    old_but_queued = await store.session(LONG_AGO)
    await store.append(old_but_queued, [UserMessage(message_id="m", text="hi")], wake=True)
    second = await store.create_tenant("second")
    older_tenant = await store.session(LONG_AGO, second.id)
    used_since = await store.session(LONG_AGO)
    recent = await store.session(LONG_AGO + 2 * DAY)
    await store.append(used_since, [UserMessage(message_id="m", text="hi")])

    deleted = await deletion.delete_idle_sessions(store, sandboxes, LONG_AGO + DAY)

    assert deleted == 2
    assert set(sandboxes.destroyed) == {old, older_tenant}
    assert await store.sessions() == {old_but_queued, used_since, recent}
    assert await store.sessions(second.id) == set()


async def test_a_session_somebody_came_back_to_during_the_sweep_is_kept() -> None:
    class Revisited(DatedStore):
        async def list_idle_sessions(self, before: datetime, *, limit: int) -> list[str]:
            listed = await super().list_idle_sessions(before, limit=limit)
            if back in listed:
                self.at = LONG_AGO + 2 * DAY
                await self.append(back, [UserMessage(message_id="m", text="hi")], wake=True)
            return listed

    store, sandboxes = Revisited(), FakeSandboxes()
    old, back = await store.session(LONG_AGO), await store.session(LONG_AGO)

    assert await deletion.delete_idle_sessions(store, sandboxes, LONG_AGO + DAY) == 1

    assert sandboxes.destroyed == [old]
    assert await store.sessions() == {back}


async def test_a_session_resumed_during_its_deletion_is_kept_or_the_message_refused() -> None:
    """Not both: a message that was accepted, in a session that is then deleted."""
    accepted: list[str] = []

    class Resumed(FakeSandboxes):
        async def destroy(self, session_id: str) -> None:
            with contextlib.suppress(NotFound):
                await store.append(session_id, [UserMessage(message_id="m", text="hi")], wake=True)
                accepted.append(session_id)
            await super().destroy(session_id)

    store = DatedStore()
    for _ in range(2):
        await store.session(LONG_AGO)

    await deletion.delete_idle_sessions(store, Resumed(), LONG_AGO + DAY)

    assert set(accepted) == await store.sessions()


async def test_two_sweeps_at_once_delete_each_session_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Every process with a worker sweeps, and those that start together sweep together."""
    counts: list[int] = []

    class Shared(FakeSandboxes):
        async def destroy(self, session_id: str) -> None:
            if not counts:
                counts.append(0)
                counts[0] = await deletion.delete_idle_sessions(store, self, LONG_AGO + DAY)
            await super().destroy(session_id)

    store, sandboxes = DatedStore(), Shared()
    sessions = [await store.session(LONG_AGO) for _ in range(4)]

    counts.append(await deletion.delete_idle_sessions(store, sandboxes, LONG_AGO + DAY))

    assert sum(counts) == 4
    assert sorted(sandboxes.destroyed) == sorted(sessions)
    assert await store.sessions() == set()
    assert caplog.records == []


async def test_a_session_whose_files_are_stuck_does_not_keep_the_others(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(deletion, "_PAGE", 1)
    store = DatedStore()
    stuck = await store.session(LONG_AGO)
    others = [await store.session(LONG_AGO + timedelta(seconds=n)) for n in range(1, 4)]
    sandboxes = StuckSandboxes(stuck)

    assert await deletion.delete_idle_sessions(store, sandboxes, LONG_AGO + DAY) == 4

    assert sandboxes.destroyed == others
    assert await store.sessions() == set()
    assert await store.list_deleted_sessions() == [stuck]
    assert caplog.text.count("could not remove the files of a deleted session") == 1


async def test_the_sweep_goes_on_after_one_that_failed(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(deletion, "_SWEEP_EVERY_S", 0.001)

    class Restarting(DatedStore):
        down = True

        async def list_idle_sessions(self, before: datetime, *, limit: int) -> list[str]:
            if self.down:
                self.down = False
                raise ConnectionError("the database is restarting")
            return await super().list_idle_sessions(before, limit=limit)

    store = Restarting()
    await store.session(LONG_AGO)
    kept = await store.session(LONG_AGO + 3 * DAY)
    now = LONG_AGO + 10 * DAY

    with caplog.at_level(logging.INFO, logger=deletion.__name__):
        sweep = asyncio.create_task(
            deletion.sweep(store, FakeSandboxes(), retention_days=8, now=lambda: now)
        )
        for _ in range(1000):
            await asyncio.sleep(0.001)
            if "deleted 1 sessions" in caplog.text:
                break
        sweep.cancel()
        await asyncio.wait({sweep})

    assert await store.sessions() == {kept}
    assert "the sweep failed" in caplog.text
    assert "deleted 1 sessions idle for more than 8 days" in caplog.text


@pytest.mark.parametrize(
    ("role", "retention_days", "swept"),
    [("all", 30, True), ("worker", 30, True), ("api", 30, False), ("all", None, False)],
)
async def test_a_server_with_a_worker_sweeps_and_deletes_idle_sessions_when_told_to(
    role: str, retention_days: int | None, swept: bool
) -> None:
    store = DatedStore()
    old = await store.session(datetime.now(UTC) - 31 * DAY)
    kept = await store.session(datetime.now(UTC) - 29 * DAY)
    left = await store.session(datetime.now(UTC))
    await store.delete_session(left)  # and then the process that did this was gone

    config = api_config(role=role, retention_days=retention_days)
    async with launch(config=config, store=store) as harness:
        for _ in range(50):
            await asyncio.sleep(0.001)
        destroyed = list(harness.sandboxes.destroyed)

    assert destroyed == ([left] if role != "api" else []) + ([old] if swept else [])
    assert await store.sessions() == ({kept} if swept else {old, kept})
