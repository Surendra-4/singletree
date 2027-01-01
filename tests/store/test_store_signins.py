"""What a sign-in through an identity provider keeps, checked against every store."""

from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest

from singletree.protocols import NotFound, PendingSignIn

from .conftest import Backend, Database

ADA, BOB = "ada@example.com", "bob@example.com"
PENDING = PendingSignIn(nonce="the-nonce", verifier="the-verifier", return_to="/#/new")


async def test_a_pending_sign_in_is_taken_once_and_by_its_browser_only(backend: Backend) -> None:
    store = backend.store
    state = await store.create_pending_sign_in(PENDING, browser="this browser", ttl_s=600)

    stored = await backend.dump()
    assert state.startswith("ststate_")
    assert len(state) == len("ststate_") + 43  # 256 random bits
    assert state not in stored
    assert "this browser" not in stored
    for wrong in ("", "ststate_" + "x" * 43):
        assert await store.redeem_pending_sign_in(wrong, browser="this browser") is None
    assert await store.redeem_pending_sign_in(state, browser="another browser") is None
    assert await store.redeem_pending_sign_in(state, browser="this browser") == PENDING
    assert await store.redeem_pending_sign_in(state, browser="this browser") is None


async def test_a_pending_sign_in_expires(backend: Backend) -> None:
    store = backend.store
    state = await store.create_pending_sign_in(PENDING, browser="b", ttl_s=0.05)
    await backend.elapse(0.1)

    assert await store.redeem_pending_sign_in(state, browser="b") is None


async def test_a_browser_session_lasts_until_it_expires_or_is_ended(backend: Backend) -> None:
    store = backend.store
    tenant = await store.create_tenant("ada", email=ADA)

    async def sign_in(session_s: float) -> str:
        _, token = await store.create_browser_session(
            tenant.id, email=ADA, name="Ada", verified=True, session_s=session_s
        )
        return token

    session, token = await store.create_browser_session(
        tenant.id, email=ADA, name="Ada", verified=False, session_s=3600
    )
    short, gone = await sign_in(0.05), await sign_in(60)
    await backend.elapse(0.1)

    await store.delete_browser_session(gone)

    assert (session.tenant_id, session.email, session.name) == (tenant.id, ADA, "Ada")
    assert session.verified is False
    assert session.expires_at - session.created_at == timedelta(hours=1)
    assert await store.get_browser_session(token) == session
    assert await store.list_browser_sessions() == [session]
    for ended in (short, gone, "", "\x00"):
        assert await store.get_browser_session(ended) is None
    stored = await backend.dump()
    assert token.startswith("stsignin_")
    assert token not in stored
    assert await store.resolve_api_key(token) is None
    assert await store.get_admin_session(token) is None


async def test_sessions_are_ended_by_address_or_by_tenant(backend: Backend) -> None:
    store = backend.store
    ada = await store.create_tenant("ada", email=ADA)
    bob = await store.create_tenant("bob", email=BOB)

    async def sign_in(tenant_id: str, email: str, session_s: float = 60) -> str:
        _, token = await store.create_browser_session(
            tenant_id, email=email, name="", verified=True, session_s=session_s
        )
        return token

    hers = [await sign_in(ada.id, ADA), await sign_in(ada.id, ADA)]
    await sign_in(ada.id, ADA, session_s=0.05)
    his = await sign_in(bob.id, BOB)
    await backend.elapse(0.1)

    assert await store.delete_browser_sessions() == 0
    assert await store.delete_browser_sessions(email=ADA) == 2
    assert [await store.get_browser_session(token) for token in hers] == [None, None]
    assert await store.get_browser_session(his) is not None
    assert await store.delete_browser_sessions(tenant_id=bob.id) == 1
    assert await store.get_browser_session(his) is None


async def test_a_session_needs_a_tenant_and_goes_with_it(backend: Backend) -> None:
    store = backend.store
    tenant = await store.create_tenant("ada", email=ADA)
    _, token = await store.create_browser_session(
        tenant.id, email=ADA, name="Ada", verified=True, session_s=60
    )

    assert await store.delete_tenant(tenant.id)

    assert await store.get_browser_session(token) is None
    assert await store.list_browser_sessions() == []
    with pytest.raises(NotFound, match=tenant.id):
        await store.create_browser_session(
            tenant.id, email=ADA, name="Ada", verified=True, session_s=60
        )


async def test_an_address_finds_its_oldest_tenant_or_gets_one(backend: Backend) -> None:
    store = backend.store
    await store.create_tenant("nobody")
    oldest = await store.create_tenant("first of two", email="Ada@Example.COM")
    await store.create_tenant("second", email=ADA)

    assert await store.tenant_for_email(ADA, name="Ada") == oldest
    made = await store.tenant_for_email(BOB, name="Bob")
    assert (made.name, made.email) == ("Bob", BOB)
    assert await store.tenant_for_email(BOB, name="Robert") == made
    assert await store.get_tenant(made.id) == made
    assert len(await store.list_tenants()) == 4


async def test_an_address_finds_its_tenant_in_any_case_whenever_it_was_set(
    backend: Backend,
) -> None:
    """Case as Python folds it, which SQL's lower() does not: ß is ss."""
    store = backend.store
    street = await store.create_tenant("street", email="Straße@Example.com")
    bob = await store.create_tenant("bob")
    await store.set_tenant_email(bob.id, "BOB@Example.com")

    assert await store.tenant_for_email("strasse@example.com", name="x") == street
    assert (await store.tenant_for_email(BOB, name="x")).id == bob.id

    await store.set_tenant_email(bob.id, None)
    made = await store.tenant_for_email(BOB, name="Bob")
    assert made.id not in (street.id, bob.id)
    assert (made.name, made.email) == ("Bob", BOB)


async def test_callers_that_ask_for_a_new_address_at_once_get_one_tenant(
    database: Database,
) -> None:
    """Each with a store of its own, as processes have."""
    stores = [await database.open() for _ in range(4)]
    try:
        await stores[0].migrate()
        for n in range(10):
            email = f"user{n}@example.com"
            found = await asyncio.gather(
                *(store.tenant_for_email(email, name="u") for store in stores for _ in range(3))
            )
            assert len({tenant.id for tenant in found}) == 1
        assert len(await stores[0].list_tenants()) == 10
    finally:
        await asyncio.gather(*(store.close() for store in stores))


async def test_of_callers_that_bring_one_state_at_once_one_gets_the_sign_in(
    database: Database,
) -> None:
    stores = [await database.open() for _ in range(4)]
    try:
        await stores[0].migrate()
        for _ in range(10):
            state = await stores[0].create_pending_sign_in(PENDING, browser="b", ttl_s=60)

            answers = await asyncio.gather(
                *(
                    store.redeem_pending_sign_in(state, browser="b")
                    for store in stores
                    for _ in range(3)
                )
            )

            assert [answer for answer in answers if answer is not None] == [PENDING]
    finally:
        await asyncio.gather(*(store.close() for store in stores))
