"""Tenants and keys as an operator manages them, checked against every store."""

from __future__ import annotations

import asyncio
import contextlib
from datetime import date, timedelta

import pytest

from singletree.deletion import delete_tenant
from singletree.events import SessionConfig
from singletree.protocols import NotFound

from .conftest import Backend


async def test_tenants_are_listed_oldest_first(backend: Backend) -> None:
    store = backend.store
    assert await store.list_tenants() == []

    tenants = [await store.create_tenant(name) for name in ("zeta", "acme", "acme")]

    assert await store.list_tenants() == tenants


async def test_a_deleted_tenant_takes_its_keys_and_its_usage_with_it(backend: Backend) -> None:
    store = backend.store
    gone = await store.create_tenant("acme")
    kept = await store.create_tenant("acme")
    _, gone_secret = await store.create_api_key(gone.id)
    kept_key, kept_secret = await store.create_api_key(kept.id)
    doomed, _ = [await store.create_session(t.id, SessionConfig()) for t in (gone, kept)]

    assert await store.delete_tenant(gone.id) is False
    assert await store.list_tenants() == [gone, kept]
    assert await store.resolve_api_key(gone_secret) is not None
    await store.delete_session(doomed.id)
    assert await store.delete_tenant(gone.id) is True

    assert await store.list_tenants() == [kept]
    assert await store.get_tenant(gone.id) is None
    assert await store.list_api_keys(gone.id) == []
    assert await store.resolve_api_key(gone_secret) is None
    found = await store.resolve_api_key(kept_secret)
    assert found is not None
    assert found.id == kept_key.id
    for tenant, sessions in ((gone, 0), (kept, 1)):
        usage = await store.read_usage(tenant.id, since=date.min, until=date.max)
        assert usage.sessions == sessions
    with pytest.raises(NotFound, match=gone.id):
        await store.delete_tenant(gone.id)


async def test_no_session_is_made_for_a_tenant_that_does_not_exist(backend: Backend) -> None:
    store = backend.store

    with pytest.raises(NotFound, match="tenant ten_missing"):
        await store.create_session("ten_missing", SessionConfig())

    assert await store.list_sessions("ten_missing") == []
    used = await store.read_usage("ten_missing", since=date.min, until=date.max)
    assert used.sessions == 0


class NoFiles:
    """The one method of a SandboxProvider that deleting needs."""

    async def destroy(self, session_id: str) -> None:
        return None


async def test_a_tenant_deleted_while_sessions_are_made_for_it_leaves_none(
    backend: Backend,
) -> None:
    """Whatever comes first in the database."""
    store = backend.store

    async def make(tenant_id: str) -> None:
        with contextlib.suppress(NotFound):
            await store.create_session(tenant_id, SessionConfig())

    for _ in range(5):
        tenant = await store.create_tenant("acme")
        await make(tenant.id)

        await asyncio.gather(
            *(make(tenant.id) for _ in range(3)),
            delete_tenant(store, NoFiles(), tenant.id),
            *(make(tenant.id) for _ in range(3)),
        )

        assert await store.get_tenant(tenant.id) is None
        assert await store.list_sessions(tenant.id) == []
        used = await store.read_usage(tenant.id, since=date.min, until=date.max)
        assert used.sessions == 0


async def test_a_key_is_found_by_its_id(backend: Backend) -> None:
    store = backend.store
    tenant = await store.create_tenant("acme")
    key, _ = await store.create_api_key(tenant.id, label="ci")

    assert await store.get_api_key(key.id) == key
    assert await store.get_api_key("key_missing") is None


async def test_a_key_shows_the_last_day_it_was_used_on(backend: Backend) -> None:
    store = backend.store
    tenant = await store.create_tenant("acme")
    used, secret = await store.create_api_key(tenant.id)
    unused, _ = await store.create_api_key(tenant.id)

    assert (used.last_used_on, unused.last_used_on) == (None, None)
    first = await store.resolve_api_key(secret)
    again = await store.resolve_api_key(secret)

    assert first is not None
    assert first == again == used.model_copy(update={"last_used_on": first.last_used_on})
    assert first.last_used_on in (used.created_at.date(), used.created_at.date() + timedelta(1))
    assert await store.list_api_keys(tenant.id) == [first, unused]


@pytest.mark.parametrize("backend", ["memory", "sqlite"], indirect=True)
async def test_the_day_a_key_was_used_on_moves_with_its_use(backend: Backend) -> None:
    """In the stores whose clock a test can move."""
    store = backend.store
    tenant = await store.create_tenant("acme")
    key, secret = await store.create_api_key(tenant.id)
    await store.resolve_api_key(secret)
    await backend.elapse(3 * 86_400)

    async def last_used() -> date | None:
        found = await store.get_api_key(key.id)
        assert found is not None
        return found.last_used_on

    assert await last_used() == key.created_at.date()
    await store.resolve_api_key(secret)
    assert await last_used() == key.created_at.date() + timedelta(days=3)
