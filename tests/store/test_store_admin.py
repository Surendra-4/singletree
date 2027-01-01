"""What the admin page reads, and its sign-in codes and sessions, checked against every store."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta

import pytest

from singletree.events import (
    ModelCompleted,
    RunCompleted,
    RunStarted,
    SessionConfig,
    Usage,
)
from singletree.protocols import (
    ActiveTenants,
    DayUsage,
    EventStore,
    NotFound,
    TenantCounts,
    TenantPage,
    TenantPlace,
    TenantSort,
    TenantStats,
    tenant_place,
)
from singletree.store.memory import MemoryStore
from singletree.store.postgres import PostgresStore
from singletree.store.sqlite import SqliteStore
from singletree.store.usage import Counts

from .conftest import Backend, Database, message

ADA, BOB = "ada@example.com", "bob@example.com"


def step(prompt_tokens: int, completion_tokens: int) -> ModelCompleted:
    usage = Usage(prompt_tokens=prompt_tokens, completion_tokens=completion_tokens)
    return ModelCompleted(call_id="c", usage=usage)


RUN = [RunStarted(run_id="r"), step(30, 5), RunCompleted(run_id="r", status="completed")]


def used(active: int, **counts: int) -> DayUsage:
    return DayUsage(active_tenants=active, **Counts(**counts)._asdict())


async def age(store: EventStore, days: int) -> None:
    """Move every tenant and every row of usage `days` days into the past. A store stamps them
    with its own clock, and PostgreSQL's cannot be set."""
    shift = timedelta(days=days)
    if isinstance(store, MemoryStore):
        store._usage = defaultdict(
            Counts, {(tenant, day - shift): c for (tenant, day), c in store._usage.items()}
        )
        store._tenants = {
            i: t.model_copy(update={"created_at": t.created_at - shift})
            for i, t in store._tenants.items()
        }
        return
    # The rows of usage move out of the way first, so that none lands on one yet to move.
    far = 400_000
    if isinstance(store, SqliteStore):
        await store._write("UPDATE tenant_usage SET day = date(day, ?)", f"+{far} days")
        await store._write("UPDATE tenant_usage SET day = date(day, ?)", f"-{far + days} days")
        micros = shift // timedelta(microseconds=1)
        await store._write("UPDATE tenants SET created_at = created_at - ?", micros)
        return
    assert isinstance(store, PostgresStore)
    await store._fetch("UPDATE tenant_usage SET day = day + $1::integer", far)
    await store._fetch("UPDATE tenant_usage SET day = day - $1::integer", far + days)
    await store._fetch(
        "UPDATE tenants SET created_at = created_at - make_interval(days => $1)", days
    )


def day_of(moment: datetime) -> date:
    return moment.astimezone(UTC).date()


async def listed(
    store: EventStore,
    today: date,
    sort: TenantSort,
    *,
    descending: bool = False,
    search: str = "",
    after: TenantPlace | None = None,
    limit: int = 100,
) -> TenantPage:
    return await store.page_tenant_stats(
        today=today, search=search, sort=sort, descending=descending, after=after, limit=limit
    )


async def test_a_tenant_keeps_the_email_it_is_given(backend: Backend) -> None:
    store = backend.store
    ada = await store.create_tenant("ada", email=ADA)
    bob = await store.create_tenant("bob")
    assert (ada.email, bob.email) == (ADA, None)
    assert await store.list_tenants() == [ada, bob]

    await store.set_tenant_email(bob.id, BOB)
    await store.set_tenant_email(ada.id, None)

    assert await store.get_tenant(ada.id) == ada.model_copy(update={"email": None})
    assert await store.get_tenant_by_name("bob") == bob.model_copy(update={"email": BOB})
    with pytest.raises(NotFound, match="ten_missing"):
        await store.set_tenant_email("ten_missing", ADA)


async def test_tenants_are_counted_by_when_they_were_created(backend: Backend) -> None:
    store = backend.store
    # Each aging moves all the tenants there are: they end up 40, 29, 6 and 0 days old.
    for days, email in ((11, None), (23, ADA), (6, BOB), (0, None)):
        last = await store.create_tenant("user", email=email)
        await age(store, days)
    today = day_of(last.created_at)

    assert await store.count_tenants(today) == TenantCounts(
        total=4, with_email=2, new_today=1, new_7d=2, new_30d=3
    )
    tomorrow = await store.count_tenants(today + timedelta(days=1))
    assert (tomorrow.new_today, tomorrow.new_7d, tomorrow.new_30d) == (0, 1, 2)
    new = await store.count_new_tenants(since=today - timedelta(days=29), until=today)
    assert new == {today - timedelta(days=days): 1 for days in (29, 6, 0)}
    assert await store.count_new_tenants(since=today + timedelta(days=1), until=today) == {}


@pytest.mark.parametrize(
    ("later", "active"),
    [
        (0, (1, 1, 1)),
        (1, (0, 1, 1)),
        (6, (0, 1, 1)),
        (7, (0, 0, 1)),
        (29, (0, 0, 1)),
        (30, (0, 0, 0)),
    ],
)
async def test_a_tenant_is_active_today_within_7_days_and_within_30(
    backend: Backend, later: int, active: tuple[int, int, int]
) -> None:
    store = backend.store
    tenant = await store.create_tenant("ada")
    await store.create_session(tenant.id, SessionConfig())
    await store.create_tenant("who never came")

    asked = day_of(tenant.created_at) + timedelta(days=later)

    today, week, month = active
    assert await store.count_active_tenants(asked) == ActiveTenants(
        today=today, week=week, month=month
    )


async def test_tokens_without_a_new_session_or_run_do_not_make_a_tenant_active(
    backend: Backend,
) -> None:
    """A run that began before midnight ends after it: its tokens belong to the new day, and
    nobody did anything on that day."""
    store = backend.store
    tenant = await store.create_tenant("ada")
    session = await store.create_session(tenant.id, SessionConfig())
    await store.append(session.id, [RunStarted(run_id="r")])
    await age(store, 3)
    await store.append(session.id, RUN[1:])
    today = day_of(tenant.created_at)
    created = today - timedelta(days=3)

    assert await store.count_active_tenants(today) == ActiveTenants(today=0, week=1, month=1)
    days = await store.read_days(since=created, until=today)
    assert days == {
        created: used(1, sessions=1, runs=1),
        today: used(0, completed=1, prompt_tokens=30, completion_tokens=5),
    }
    stats = await store.read_tenant_stats(today=today, tenant_id=tenant.id)
    assert stats is not None
    assert (stats.last_active_day, stats.runs_30d, stats.tokens_30d) == (created, 1, 35)


async def test_the_days_add_up_every_tenant_or_one(backend: Backend) -> None:
    store = backend.store
    ada, bob = await store.create_tenant("ada"), await store.create_tenant("bob")
    for tenant in (ada, bob):
        session = await store.create_session(tenant.id, SessionConfig())
        await store.append(session.id, RUN)
    await age(store, 2)
    session = await store.create_session(ada.id, SessionConfig())
    await store.append(session.id, RUN)
    today = day_of(ada.created_at)
    before = today - timedelta(days=2)
    one = {"sessions": 1, "runs": 1, "completed": 1, "prompt_tokens": 30, "completion_tokens": 5}
    two = {name: 2 * count for name, count in one.items()}

    everyone = await store.read_days(since=before, until=today)

    assert everyone == {before: used(2, **two), today: used(1, **one)}
    assert await store.read_days(since=today, until=today) == {today: used(1, **one)}
    assert await store.read_days(since=before, until=today, tenant_id=bob.id) == {
        before: used(1, **one)
    }
    assert await store.read_days(since=before, until=today, tenant_id="ten_missing") == {}


async def test_the_live_sessions_are_counted_and_the_longest_unchanged_listed_first(
    backend: Backend,
) -> None:
    store = backend.store
    ada, bob = await store.create_tenant("ada"), await store.create_tenant("bob")
    made = [await store.create_session(t.id, SessionConfig()) for t in (ada, ada, bob, bob, ada)]
    running, queued, waiting, idle, expired = (session.id for session in made)
    await store.append(running, [message(1)], wake=True)
    assert await store.claim("w1", lease_s=60) == [running]
    await store.append(waiting, [message(2)], wake=True)
    assert await store.claim("w1", lease_s=60) == [waiting]
    await store.release(waiting, "w1", seen_seq=2, waiting=True)
    await store.append(expired, [message(3)], wake=True)
    assert await store.claim("w1", lease_s=0.05) == [expired]
    await backend.elapse(0.1)
    await store.append(queued, [message(4)], wake=True)

    live = await store.read_live_sessions(limit=50)

    assert (live.total, live.queued, live.running, live.tenants) == (5, 2, 1, 1)
    assert [(s.session_id, s.status, s.tenant_name) for s in live.oldest] == [
        (running, "running", "ada"),
        (expired, "queued", "ada"),
        (queued, "queued", "ada"),
    ]
    assert [s.tenant_id for s in live.oldest] == [ada.id] * 3
    record = await store.get_session(queued)
    assert record is not None
    assert live.oldest[-1].since == record.updated_at
    one = await store.read_live_sessions(limit=1)
    assert (one.queued, one.running, [s.session_id for s in one.oldest]) == (2, 1, [running])
    assert idle not in [s.session_id for s in live.oldest]


async def test_a_tenant_is_listed_with_what_it_keeps_and_uses(backend: Backend) -> None:
    store = backend.store
    ada = await store.create_tenant("ada", email=ADA)
    bob = await store.create_tenant("bob")
    await store.create_api_key(ada.id, label="laptop")
    await store.create_api_key(ada.id)
    revoked, _ = await store.create_api_key(ada.id)
    await store.revoke_api_key(revoked.id)
    old = await store.create_session(ada.id, SessionConfig())
    await store.append(old.id, RUN)
    await age(store, 30)  # out of the 30 days
    queued = await store.create_session(ada.id, SessionConfig())
    await store.append(queued.id, [*RUN, message(1)], wake=True)
    today = day_of(ada.created_at)

    everyone = await listed(store, today, "created")

    mine, others = everyone.stats
    assert mine.tenant == ada.model_copy(update={"created_at": ada.created_at - timedelta(days=30)})
    assert (mine.last_active_day, mine.active_now, mine.sessions, mine.keys) == (today, True, 2, 2)
    assert (mine.runs_30d, mine.tokens_30d) == (1, 35)
    assert others.tenant.id == bob.id
    assert (others.last_active_day, others.active_now, others.sessions, others.keys) == (
        None,
        False,
        0,
        0,
    )
    assert (others.runs_30d, others.tokens_30d) == (0, 0)
    assert await store.read_tenant_stats(today=today, tenant_id=ada.id) == mine
    assert await store.read_tenant_stats(today=today, tenant_id="ten_missing") is None


async def some_tenants(store: EventStore) -> tuple[date, dict[str, str]]:
    """Names that case, code points and a locale would each sort another way, two pairs of them
    equal when casefolded; tenants never active and without an email; equal numbers and days.
    The day it is for the store, and the ids by name."""
    made = [await store.create_tenant("émile", email="Émile@example.com")]
    session = await store.create_session(made[0].id, SessionConfig())
    await store.append(session.id, RUN)
    await age(store, 3)
    for name, email in (
        ("bea", None),
        ("Bea", "bea@example.com"),
        ("adam", "ADAM@example.com"),
        ("fred", "Fred@Example.com"),
        ("Straße", "straße@example.com"),
        ("STRASSE", None),
    ):
        made.append(await store.create_tenant(name, email=email))
        if name in ("adam", "fred"):
            session = await store.create_session(made[-1].id, SessionConfig())
            await store.append(session.id, RUN)
            await store.append(session.id, RUN)
    return day_of(made[-1].created_at), {tenant.name: tenant.id for tenant in made}


def by_id(ids: dict[str, str], *names: str) -> list[str]:
    return sorted(names, key=ids.__getitem__)


@pytest.mark.parametrize("sort", ["last_active", "name", "created", "runs", "tokens"])
@pytest.mark.parametrize("descending", [False, True])
async def test_tenants_are_listed_in_the_order_of_their_places_a_page_at_a_time(
    backend: Backend, sort: TenantSort, descending: bool
) -> None:
    store = backend.store
    today, ids = await some_tenants(store)
    everyone = [await store.read_tenant_stats(today=today, tenant_id=i) for i in ids.values()]
    expected = sorted(everyone, key=lambda stats: tenant_place(stats, sort), reverse=descending)

    paged: list[TenantStats] = []
    after = None
    while True:
        page = await listed(store, today, sort, descending=descending, after=after, limit=2)
        assert (page.total, page.matching) == (7, 7)
        paged += page.stats
        if len(page.stats) < 2:
            break
        after = tenant_place(page.stats[-1], sort)

    assert paged == expected


async def test_names_sort_casefolded_by_code_point_and_those_never_active_first(
    backend: Backend,
) -> None:
    """Not as a locale would: there `émile` comes before `fred`."""
    store = backend.store
    today, ids = await some_tenants(store)

    async def names(sort: TenantSort, *, descending: bool = False) -> list[str]:
        page = await listed(store, today, sort, descending=descending)
        return [stats.tenant.name for stats in page.stats]

    equal_names = [*by_id(ids, "bea", "Bea"), "fred", *by_id(ids, "Straße", "STRASSE")]
    assert await names("name") == ["adam", *equal_names, "émile"]
    never = by_id(ids, "bea", "Bea", "Straße", "STRASSE")
    today_too = by_id(ids, "adam", "fred")
    assert await names("last_active") == [*never, "émile", *today_too]
    assert await names("last_active", descending=True) == [*today_too[::-1], "émile", *never[::-1]]
    assert (await names("runs", descending=True))[:3] == [*today_too[::-1], "émile"]


async def test_a_search_finds_a_part_of_a_casefolded_name_or_email(backend: Backend) -> None:
    store = backend.store
    today, ids = await some_tenants(store)

    async def found(search: str) -> tuple[int, int, list[str]]:
        page = await listed(store, today, "name", search=search)
        return page.total, page.matching, [stats.tenant.name for stats in page.stats]

    assert await found("strasse") == (7, 2, by_id(ids, "Straße", "STRASSE"))
    assert await found("émile@") == (7, 1, ["émile"])
    assert await found("nobody") == (7, 0, [])
    everyone = await found("")
    assert everyone[:2] == (7, 7)
    with_email = ["adam", "Bea", "fred", "Straße", "émile"]
    assert await found("@example.com") == (7, 5, with_email)
    first = await listed(store, today, "name", search="@example.com", descending=True, limit=3)
    rest = await listed(
        store,
        today,
        "name",
        search="@example.com",
        descending=True,
        after=tenant_place(first.stats[-1], "name"),
    )
    assert [stats.tenant.name for stats in (*first.stats, *rest.stats)] == with_email[::-1]
    assert (rest.total, rest.matching) == (7, 5)


async def test_a_sign_in_code_works_once_and_stores_no_secret(backend: Backend) -> None:
    store = backend.store
    code, expires_at = await store.create_admin_code(ADA, ttl_s=900)

    redeemed = await store.redeem_admin_code(code, emails=(BOB, ADA), session_s=3600)

    assert redeemed is not None
    session, token = redeemed
    assert session.email == ADA
    assert session.expires_at - session.created_at == timedelta(hours=1)
    assert abs((expires_at - session.created_at).total_seconds() - 900) < 60
    assert code.startswith("stlink_")
    assert token.startswith("stadmin_")
    assert len(code) == len("stlink_") + 43  # 256 random bits
    assert len(token) == len("stadmin_") + 43
    assert await store.redeem_admin_code(code, emails=(ADA,), session_s=3600) is None
    assert await store.get_admin_session(token) == session
    assert await store.list_admin_sessions() == [session]
    stored = await backend.dump()
    assert ADA in stored
    assert code not in stored
    assert token not in stored
    assert await store.resolve_api_key(token) is None
    assert await store.resolve_api_key(code) is None


async def test_a_code_of_another_list_or_kind_or_that_expired_opens_nothing(
    backend: Backend,
) -> None:
    store = backend.store
    tenant = await store.create_tenant("ada")
    _, key = await store.create_api_key(tenant.id)
    code, _ = await store.create_admin_code(ADA, ttl_s=900)
    short, _ = await store.create_admin_code(ADA, ttl_s=0.05)
    await backend.elapse(0.1)

    for wrong in ("", "stlink_" + "x" * 43, key, short, "\x00"):
        assert await store.redeem_admin_code(wrong, emails=(ADA,), session_s=60) is None
        assert await store.get_admin_session(wrong) is None
    assert await store.redeem_admin_code(code, emails=(), session_s=60) is None
    assert await store.redeem_admin_code(code, emails=(BOB,), session_s=60) is None
    # A refusal does not use the code up, and the code is not a session.
    assert await store.get_admin_session(code) is None
    assert await store.redeem_admin_code(code, emails=(ADA,), session_s=60) is not None


async def test_a_session_ends_when_it_expires_and_when_it_is_deleted(backend: Backend) -> None:
    store = backend.store
    tokens = []
    for session_s in (0.05, 60, 60):
        code, _ = await store.create_admin_code(ADA, ttl_s=60)
        redeemed = await store.redeem_admin_code(code, emails=(ADA,), session_s=session_s)
        assert redeemed is not None
        tokens.append(redeemed[1])
    await backend.elapse(0.1)
    short, gone, kept = tokens

    await store.delete_admin_session(gone)

    assert await store.get_admin_session(short) is None
    assert await store.get_admin_session(gone) is None
    session = await store.get_admin_session(kept)
    assert session is not None
    assert await store.list_admin_sessions() == [session]


async def test_the_sign_ins_of_an_address_or_of_all_but_some_are_ended(backend: Backend) -> None:
    store = backend.store

    async def sign_in(email: str) -> str:
        code, _ = await store.create_admin_code(email, ttl_s=60)
        redeemed = await store.redeem_admin_code(code, emails=(email,), session_s=60)
        assert redeemed is not None
        return redeemed[1]

    first, second, theirs = await sign_in(ADA), await sign_in(ADA), await sign_in(BOB)
    unused, _ = await store.create_admin_code(ADA, ttl_s=60)

    assert await store.delete_admin_signins(ADA) == (2, 1)

    assert await store.get_admin_session(first) is None
    assert await store.get_admin_session(second) is None
    assert await store.redeem_admin_code(unused, emails=(ADA,), session_s=60) is None
    assert await store.get_admin_session(theirs) is not None
    assert await store.delete_admin_signins(ADA) == (0, 0)

    back = await sign_in(ADA)
    unused, _ = await store.create_admin_code(BOB, ttl_s=60)
    await store.keep_admin_signins((ADA,))

    assert await store.get_admin_session(back) is not None
    assert await store.get_admin_session(theirs) is None
    assert await store.redeem_admin_code(unused, emails=(BOB,), session_s=60) is None
    await store.keep_admin_signins(())
    assert await store.list_admin_sessions() == []


async def test_of_callers_that_bring_one_code_at_once_one_gets_a_session(
    database: Database,
) -> None:
    """Each with a store of its own, as processes have."""
    stores = [await database.open() for _ in range(4)]
    try:
        await stores[0].migrate()
        for _ in range(10):
            code, _ = await stores[0].create_admin_code(ADA, ttl_s=60)

            answers = await asyncio.gather(
                *(
                    store.redeem_admin_code(code, emails=(ADA,), session_s=60)
                    for store in stores
                    for _ in range(3)
                )
            )

            assert len([answer for answer in answers if answer is not None]) == 1
        assert len(await stores[0].list_admin_sessions()) == 10
    finally:
        await asyncio.gather(*(store.close() for store in stores))
