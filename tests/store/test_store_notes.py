"""The notes a tenant's sessions keep, checked against every store."""

from __future__ import annotations

import asyncio
import itertools

import pytest

from singletree.events import SessionConfig
from singletree.protocols import EventStore, Note, NotFound

from .conftest import Backend

LIMIT = 100


@pytest.fixture(autouse=True)
def ids_in_order(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ids of one millisecond sort by chance. Counted ones sort as they were made."""
    count = itertools.count(1)
    for kind in ("memory", "postgres", "sqlite"):
        monkeypatch.setattr(
            f"singletree.store.{kind}.new_id", lambda prefix: f"{prefix}_{next(count):04}"
        )


async def keep(store: EventStore, tenant_id: str, text: str, *, limit: int = LIMIT) -> Note:
    added = await store.add_note(tenant_id, text, written_by="model", limit=limit)
    assert added is not None
    return added[0]


async def texts(store: EventStore, tenant_id: str) -> list[str]:
    return [note.text for note in await store.list_notes(tenant_id)]


async def test_a_note_is_kept_with_who_wrote_it_and_where(backend: Backend) -> None:
    store = backend.store
    tenant = await store.create_tenant("acme")

    added = await store.add_note(
        tenant.id, "Ünïcode \"quoted\" \\N", written_by="model", session_id="ses_1", limit=LIMIT
    )

    assert added is not None
    note, created = added
    assert created
    assert (note.tenant_id, note.text) == (tenant.id, "Ünïcode \"quoted\" \\N")
    assert (note.written_by, note.session_id) == ("model", "ses_1")
    assert note.created_at.utcoffset() is not None
    assert await store.list_notes(tenant.id) == [note]


async def test_the_same_text_is_kept_once(backend: Backend) -> None:
    store = backend.store
    tenant = await store.create_tenant("acme")
    first = await keep(store, tenant.id, "tabs")

    again = await store.add_note(tenant.id, "tabs", written_by="user", limit=LIMIT)

    assert again == (first, False)
    assert await texts(store, tenant.id) == ["tabs"]


async def test_at_its_limit_a_tenant_keeps_no_more_and_still_knows_what_it_has(
    backend: Backend,
) -> None:
    store = backend.store
    tenant = await store.create_tenant("acme")
    first = await keep(store, tenant.id, "one", limit=2)
    await keep(store, tenant.id, "two", limit=2)

    assert await store.add_note(tenant.id, "three", written_by="model", limit=2) is None
    assert await store.add_note(tenant.id, "one", written_by="model", limit=2) == (first, False)
    assert await texts(store, tenant.id) == ["two", "one"]


async def test_notes_that_arrive_together_keep_to_the_limit_and_to_one_of_each(
    backend: Backend,
) -> None:
    store = backend.store
    tenant = await store.create_tenant("acme")
    arriving = ["a", "a", "a", "b", "c", "d", "e"]

    await asyncio.gather(
        *(store.add_note(tenant.id, text, written_by="model", limit=3) for text in arriving)
    )

    kept = await texts(store, tenant.id)
    assert len(kept) == len(set(kept)) == 3


async def test_notes_are_listed_newest_first_a_page_at_a_time(backend: Backend) -> None:
    store = backend.store
    tenant = await store.create_tenant("acme")
    for text in ("one", "two", "three"):
        await keep(store, tenant.id, text)

    page = await store.list_notes(tenant.id, limit=2)
    rest = await store.list_notes(tenant.id, limit=2, before=page[-1].id)

    assert [note.text for note in page] == ["three", "two"]
    assert [note.text for note in rest] == ["one"]


async def test_a_tenant_reaches_no_note_of_another(backend: Backend) -> None:
    store = backend.store
    ada, bob = await store.create_tenant("ada"), await store.create_tenant("bob")
    note = await keep(store, ada.id, "secret")

    assert await store.list_notes(bob.id) == []
    assert not await store.delete_note(bob.id, note.id)
    await store.delete_notes(bob.id)
    assert await texts(store, ada.id) == ["secret"]
    # The same words are a note of their own for each tenant.
    assert (await keep(store, bob.id, "secret")).id != note.id


async def test_notes_are_deleted_one_at_a_time_or_all_at_once(backend: Backend) -> None:
    store = backend.store
    tenant = await store.create_tenant("acme")
    one = await keep(store, tenant.id, "one")
    await keep(store, tenant.id, "two")
    await keep(store, tenant.id, "three")

    assert await store.delete_note(tenant.id, one.id)
    assert not await store.delete_note(tenant.id, one.id)
    assert await texts(store, tenant.id) == ["three", "two"]
    await store.delete_notes(tenant.id)
    assert await store.list_notes(tenant.id) == []


async def test_no_note_is_kept_for_a_tenant_that_does_not_exist(backend: Backend) -> None:
    with pytest.raises(NotFound):
        await backend.store.add_note("ten_missing", "x", written_by="model", limit=LIMIT)


async def test_a_note_stays_when_the_session_it_was_saved_in_is_deleted(backend: Backend) -> None:
    store = backend.store
    tenant = await store.create_tenant("acme")
    session = await store.create_session(tenant.id, SessionConfig())
    await store.add_note(
        tenant.id, "kept", written_by="model", session_id=session.id, limit=LIMIT
    )

    await store.delete_session(session.id)

    (note,) = await store.list_notes(tenant.id)
    assert note.session_id == session.id


async def test_a_deleted_tenant_takes_its_notes_with_it(backend: Backend) -> None:
    store = backend.store
    gone, staying = await store.create_tenant("gone"), await store.create_tenant("staying")
    await keep(store, gone.id, "what-gone-noted")
    await keep(store, staying.id, "what-staying-noted")

    assert await store.delete_tenant(gone.id)

    kept = await backend.dump()
    assert "what-gone-noted" not in kept
    assert "what-staying-noted" in kept
