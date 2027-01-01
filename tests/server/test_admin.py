"""The admin page's API: who gets in, and what it says about the users of a deployment."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
from collections.abc import AsyncIterator, Iterator, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from pydantic import JsonValue

from singletree.config import AdminConfig, Limits, ServerConfig
from singletree.events import (
    ModelCompleted,
    RunCompleted,
    RunStarted,
    SessionConfig,
    ToolCall,
    ToolCompleted,
    ToolRequested,
    Usage,
    UserMessage,
)
from singletree.logs import JsonFormatter
from singletree.protocols import AdminSession, Capabilities
from singletree.server import adminoverview
from singletree.server.state import state_of
from singletree.store.memory import MemoryStore
from singletree.store.migrations import load_migrations
from singletree.testing import ImmediateScheduler, NullModelClient

from .harness import Harness, api_config, client_for, launch, models

ADA, BOB = "ada@example.com", "bob@example.com"


class Clock:
    """The time of a store, which a test can move."""

    def __init__(self) -> None:
        self.ahead = timedelta()

    def now(self) -> datetime:
        return datetime.now(UTC) + self.ahead


def admin_config(**changes: object) -> ServerConfig:
    return api_config(admin=AdminConfig(emails=(ADA, BOB)), **changes)


@pytest.fixture
async def harness() -> AsyncIterator[Harness]:
    async with launch(config=admin_config()) as running:
        yield running


@pytest.fixture
def fresh(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every overview is made anew, for a test that asks twice within seconds."""
    monkeypatch.setattr(adminoverview, "_FRESH_S", 0.0)


async def code_for(harness: Harness, email: str = ADA) -> str:
    code, _ = await harness.store.create_admin_code(email, ttl_s=900)
    return code


async def log_in(harness: Harness, code: str) -> httpx.Response:
    return await post_login(harness, {"code": code})


async def post_login(harness: Harness, body: object) -> httpx.Response:
    # Escaped to ASCII, as `json=` does not: httpx cannot send a lone surrogate otherwise.
    return await client_for(harness.app, None).post(
        "/v1/admin/login", content=json.dumps(body), headers={"Content-Type": "application/json"}
    )


async def signed_in(harness: Harness, email: str = ADA) -> httpx.AsyncClient:
    response = await log_in(harness, await code_for(harness, email))
    assert response.status_code == 200
    return client_for(harness.app, response.json()["token"])


async def get(client: httpx.AsyncClient, path: str) -> Any:
    response = await client.get(f"/v1/admin/{path}")
    assert response.status_code == 200, response.text
    return response.json()


def run(prompt_tokens: int = 100, completion_tokens: int = 10) -> list[Any]:
    usage = Usage(prompt_tokens=prompt_tokens, completion_tokens=completion_tokens)
    return [
        RunStarted(run_id="r"),
        ModelCompleted(call_id="c", usage=usage),
        RunCompleted(run_id="r", status="completed"),
    ]


NO_USAGE: dict[str, JsonValue] = dict.fromkeys(
    (
        "sessions",
        "runs",
        "completed",
        "failed",
        "cancelled",
        "stalled",
        "budget_exhausted",
        "prompt_tokens",
        "completion_tokens",
    ),
    0,
)


# ---- signing in and out


async def test_a_code_signs_in_and_the_token_opens_the_page_until_sign_out(
    harness: Harness,
) -> None:
    response = await log_in(harness, await code_for(harness))

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"token", "email", "expires_at"}
    assert body["email"] == ADA
    expires = datetime.fromisoformat(body["expires_at"])
    assert abs(expires - datetime.now(UTC) - timedelta(hours=12)) < timedelta(minutes=1)
    admin = client_for(harness.app, body["token"])
    assert await get(admin, "me") == {"email": ADA, "expires_at": body["expires_at"]}
    assert response.headers["cache-control"] == "no-store"

    out = await admin.post("/v1/admin/logout")

    assert (out.status_code, out.content) == (204, b"")
    after = await admin.get("/v1/admin/me")
    assert after.status_code == 401
    assert after.json()["error"]["kind"] == "unauthorized"
    assert after.headers["www-authenticate"] == "Bearer"
    assert (await admin.post("/v1/admin/logout")).status_code == 401


async def test_signing_out_ends_one_session_and_not_the_others(harness: Harness) -> None:
    first, second = await signed_in(harness), await signed_in(harness)

    await first.post("/v1/admin/logout")

    assert (await first.get("/v1/admin/me")).status_code == 401
    assert (await second.get("/v1/admin/me")).status_code == 200


async def test_a_wrong_used_and_expired_code_get_the_same_answer() -> None:
    clock = Clock()
    async with launch(config=admin_config(), store=MemoryStore(now=clock.now)) as harness:
        used = await code_for(harness)
        assert (await log_in(harness, used)).status_code == 200
        expired = await code_for(harness)
        clock.ahead = timedelta(seconds=901)
        wrong = "stlink_" + "a" * 43
        odd = ("", "x" * 200, "\x00", harness.secret)

        answers = [await log_in(harness, code) for code in (used, expired, wrong, *odd)]

    assert {answer.status_code for answer in answers} == {401}
    assert {answer.text for answer in answers} == {answers[0].text}
    assert answers[0].json() == {
        "error": {"kind": "invalid_code", "message": "this sign-in link is wrong, used or expired"}
    }


async def test_of_two_requests_that_bring_one_code_at_once_one_signs_in(harness: Harness) -> None:
    code = await code_for(harness)

    answers = await asyncio.gather(log_in(harness, code), log_in(harness, code))

    assert sorted(answer.status_code for answer in answers) == [200, 401]


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"code": 7},
        {"code": "x", "email": ADA},
        [],
        {"code": "x" * 201},
        {"code": "\ud800"},
        {"code": "x", "\ud800": 1},
    ],
    ids=[
        "no code",
        "a number",
        "another field",
        "a list",
        "201 characters",
        "a lone surrogate",
        "a field named by one",
    ],
)
async def test_a_login_without_a_usable_code_is_a_bad_request(
    harness: Harness, body: object
) -> None:
    response = await post_login(harness, body)

    assert response.status_code == 422
    assert response.json()["error"]["kind"] == "invalid_request"


async def test_failed_sign_ins_are_limited_by_address_and_a_good_code_still_works(
    harness: Harness,
) -> None:
    for _ in range(30):
        assert (await log_in(harness, "wrong")).status_code == 401

    limited = await log_in(harness, "wrong")

    assert limited.status_code == 429
    assert limited.json()["error"]["kind"] == "auth_rate_limited"
    assert int(limited.headers["retry-after"]) >= 1
    # The same budget as for requests without a valid API key.
    assert (await client_for(harness.app, None).get("/v1/sessions")).status_code == 429
    assert (await log_in(harness, await code_for(harness))).status_code == 200


async def test_a_session_ends_when_it_expires() -> None:
    clock = Clock()
    config = api_config(admin=AdminConfig(emails=(ADA,), session_hours=2))
    async with launch(config=config, store=MemoryStore(now=clock.now)) as harness:
        admin = await signed_in(harness)
        clock.ahead = timedelta(hours=2, seconds=-30)
        before = await admin.get("/v1/admin/me")
        clock.ahead = timedelta(hours=2, seconds=1)
        after = await admin.get("/v1/admin/me")

    assert (before.status_code, after.status_code) == (200, 401)


async def test_an_address_taken_off_the_list_is_out_at_the_next_request(harness: Harness) -> None:
    admin, other = await signed_in(harness), await signed_in(harness, BOB)
    state = state_of(harness.app)
    unused = await code_for(harness)

    only_bob = harness.runtime.config.model_copy(update={"admin": AdminConfig(emails=(BOB,))})
    state.runtime = replace(harness.runtime, config=only_bob)

    assert (await admin.get("/v1/admin/me")).status_code == 401
    assert (await admin.get("/v1/admin/overview")).status_code == 401
    assert (await log_in(harness, unused)).status_code == 401
    assert (await other.get("/v1/admin/me")).status_code == 200


async def test_a_sign_in_ended_by_taking_the_address_off_does_not_come_back() -> None:
    store = MemoryStore()
    async with launch(config=admin_config(), store=store) as harness:
        token = (await log_in(harness, await code_for(harness))).json()["token"]
    async with launch(config=api_config(admin=AdminConfig(emails=(BOB,))), store=store):
        pass

    async with launch(config=admin_config(), store=store) as harness:
        response = await client_for(harness.app, token).get("/v1/admin/me")

    assert response.status_code == 401


async def test_an_address_is_compared_without_regard_to_case_or_space() -> None:
    config = api_config(admin=AdminConfig(emails=("  Ada@Example.COM ",)))
    assert config.admin.emails == (ADA,)
    async with launch(config=config) as harness:
        response = await log_in(harness, await code_for(harness, ADA))

    assert response.status_code == 200


async def test_with_no_addresses_there_is_no_admin_page() -> None:
    async with launch() as harness:
        code = await code_for(harness)
        anyone = client_for(harness.app, None)
        answers = [
            await log_in(harness, code),
            await anyone.post("/v1/admin/login", content=b"not even JSON"),
            await anyone.get("/v1/admin/overview"),
            await harness.client.get("/v1/admin/users"),
        ]

    for answer in answers:
        assert answer.status_code == 404
        assert answer.json()["error"] == {
            "kind": "not_found",
            "message": "no admin page on this server",
        }


async def test_a_server_without_keys_still_asks_for_a_sign_in() -> None:
    config = admin_config(auth="none")
    async with launch(config=config) as harness:
        anyone = client_for(harness.app, None, base_url="http://127.0.0.1:8642")
        refused = await anyone.get("/v1/admin/overview")
        token = (
            await anyone.post("/v1/admin/login", json={"code": await code_for(harness)})
        ).json()["token"]
        allowed = await anyone.get(
            "/v1/admin/overview", headers={"Authorization": f"Bearer {token}"}
        )

    assert (refused.status_code, allowed.status_code) == (401, 200)


class Lines(logging.Handler):
    """Every line as it is written, with the id of the request it was written for."""

    def __init__(self) -> None:
        super().__init__()
        self.setFormatter(JsonFormatter())
        self.written: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.written.append(self.format(record))


@pytest.fixture
def log(caplog: pytest.LogCaptureFixture) -> Iterator[Lines]:
    caplog.set_level(logging.DEBUG)
    lines = Lines()
    logging.getLogger().addHandler(lines)
    yield lines
    logging.getLogger().removeHandler(lines)


async def test_sign_ins_are_logged_and_counted_and_no_secret_is_logged(
    harness: Harness, log: Lines
) -> None:
    code = await code_for(harness)
    good = await log_in(harness, code)
    token = good.json()["token"]
    admin = client_for(harness.app, token)
    await get(admin, "me")
    again = await log_in(harness, code)
    await admin.post("/v1/admin/logout")
    await admin.get("/v1/admin/me")

    lines = [json.loads(line) for line in log.written]
    signins = [line for line in lines if line["message"] == "admin sign-in"]
    assert [(line.get("email"), line["outcome"], line["request_id"]) for line in signins] == [
        (ADA, "ok", good.headers["x-request-id"]),
        (None, "refused", again.headers["x-request-id"]),
    ]
    for secret in (code, token):
        assert not any(secret in line for line in log.written)
    assert any(line.get("route") == "/v1/admin/login" for line in lines)

    metrics = (await harness.client.get("/metrics")).text.splitlines()
    assert 'singletree_admin_signins_total{outcome="ok"} 1.0' in metrics
    assert 'singletree_admin_signins_total{outcome="refused"} 1.0' in metrics
    assert 'singletree_admin_signins_total{outcome="limited"} 0.0' in metrics


async def test_a_fault_during_a_sign_in_is_logged_without_the_code(log: Lines) -> None:
    class Broken(MemoryStore):
        async def redeem_admin_code(
            self, code: str, *, emails: Sequence[str], session_s: float
        ) -> tuple[AdminSession, str] | None:
            raise RuntimeError("the database went away")

    async with launch(config=admin_config(), store=Broken()) as harness:
        code = await code_for(harness)
        response = await log_in(harness, code)

    assert response.status_code == 500
    assert any("unhandled error" in line for line in log.written)
    assert not any(code in line for line in log.written)


# ---- the overview


class SlotStats(ImmediateScheduler):
    def stats(self) -> dict[str, JsonValue]:
        return {"default": {"slots": 4, "running": 3, "waiting": 2}}


async def test_the_overview_counts_users_sessions_and_today(harness: Harness) -> None:
    store = harness.store
    ada = await store.create_tenant("ada", email=ADA)
    older = await store.create_session(ada.id, SessionConfig())
    await store.append(older.id, [*run(), UserMessage(message_id="m", text="hi")], wake=True)
    newer = await store.create_session(harness.tenant_id, SessionConfig())
    await store.append(newer.id, run(5, 1), wake=True)
    assert await store.claim("w", lease_s=60, limit=1) == [older.id]
    admin = await signed_in(harness)

    overview = await get(admin, "overview")

    assert set(overview) == {
        "generated_at",
        "users",
        "sessions",
        "today",
        "live",
        "models",
        "sandboxes",
        "server",
        "since_start",
    }
    assert overview["users"] == {
        "total": 2,
        "with_email": 1,
        "new_today": 2,
        "new_7d": 2,
        "new_30d": 2,
        "active_now": 2,
        "active_today": 2,
        "active_7d": 2,
        "active_30d": 2,
    }
    assert overview["sessions"] == {"total": 2, "queued": 1, "running": 1}
    assert overview["today"] == {
        "sessions": 2,
        "runs": 2,
        "completed": 2,
        "failed": 0,
        "cancelled": 0,
        "stalled": 0,
        "budget_exhausted": 0,
        "prompt_tokens": 105,
        "completion_tokens": 11,
    }
    assert [(s["session_id"], s["user_name"], s["status"]) for s in overview["live"]] == [
        (older.id, "ada", "running"),
        (newer.id, "first", "queued"),
    ]
    assert set(overview["live"][0]) == {"session_id", "user_id", "user_name", "status", "since"}
    assert overview["live"][0]["user_id"] == ada.id
    assert overview["models"] == [
        {
            "name": "default",
            "model": "default-id",
            "backend": "unknown",
            "ready": True,
            "slots": 2,
            "busy": None,
            "waiting": None,
        }
    ]
    assert overview["sandboxes"] == {"running": 0, "max": 64}
    server = overview["server"]
    assert datetime.fromisoformat(server.pop("started_at")) <= datetime.now(UTC)
    assert server == {
        "version": server["version"],
        "store": "sqlite",
        "schema_version": load_migrations("sqlite")[-1].version,
        "role": "api",
        "auth": "api_key",
        "retention_days": None,
        "daily_limits": {"tokens_per_user": None, "runs_per_user": None},
    }


async def test_the_overview_shows_the_limits_and_at_most_50_live_sessions() -> None:
    limits = Limits(max_daily_tokens_per_tenant=1000, max_daily_runs_per_tenant=5)
    config = admin_config(limits=limits, retention_days=30)
    async with launch(config=config) as harness:
        for n in range(55):
            session = await harness.session()
            await harness.store.append(
                session, [UserMessage(message_id=f"m{n}", text="x")], wake=True
            )
        overview = await get(await signed_in(harness), "overview")

    assert len(overview["live"]) == 50
    assert overview["sessions"] == {"total": 55, "queued": 55, "running": 0}
    assert overview["server"]["daily_limits"] == {"tokens_per_user": 1000, "runs_per_user": 5}
    assert overview["server"]["retention_days"] == 30


async def test_the_overview_has_the_numbers_of_the_model_calls_of_this_process(
    harness: Harness, fresh: None
) -> None:
    admin = await signed_in(harness)
    runtime = replace(
        harness.runtime,
        scheduler=SlotStats(),
        config=harness.runtime.config.model_copy(update={"role": "all"}),
    )
    state_of(harness.app).runtime = runtime
    before = (await get(admin, "overview"))["since_start"]
    assert (before["model_calls"], before["first_token_ms_avg"], before["model_call_ms_avg"]) == (
        0,
        None,
        None,
    )
    metrics = runtime.metrics
    for outcome, calls in (("ok", 7), ("cancelled", 2), ("timeout", 1), ("server_error", 2)):
        metrics.model_calls.labels("default", outcome).inc(calls)
    for seconds in (1.0, 2.0):
        metrics.model_first_token_seconds.labels("default").observe(seconds)
        metrics.model_call_seconds.labels("default").observe(seconds * 4)
    metrics.quota_refusals.labels("runs").inc(3)

    overview = await get(admin, "overview")

    assert overview["models"][0]["slots"] == 4
    assert (overview["models"][0]["busy"], overview["models"][0]["waiting"]) == (3, 2)
    numbers = overview["since_start"]
    assert numbers["model_calls"] == 12
    assert (numbers["model_failures"], numbers["model_timeouts"]) == (3, 1)
    assert (numbers["first_token_ms_avg"], numbers["model_call_ms_avg"]) == (1500, 6000)
    assert numbers["quota_refused"] == 3


async def test_the_overview_counts_the_requests_and_their_bad_answers(
    harness: Harness, fresh: None
) -> None:
    admin = await signed_in(harness)
    before = (await get(admin, "overview"))["since_start"]
    for _ in range(31):
        await log_in(harness, "wrong")

    after = (await get(admin, "overview"))["since_start"]

    assert after["requests"] - before["requests"] == 32  # the 31 and the first overview
    assert after["rate_limited"] == before["rate_limited"] + 1
    assert after["server_errors"] == 0
    assert (after["model_calls"], after["model_call_ms_avg"]) == (None, None)  # role "api"


async def test_the_overview_may_be_a_copy_two_seconds_old(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin = await signed_in(harness)
    first = await get(admin, "overview")
    await harness.store.create_tenant("another")

    again = await get(admin, "overview")
    assert again == first

    monkeypatch.setattr(adminoverview, "_FRESH_S", 0.0)
    assert (await get(admin, "overview"))["users"]["total"] == 2


class DownModelClient(NullModelClient):
    async def capabilities(self) -> Capabilities:
        raise AssertionError("a server that is down was asked what it can do")

    async def check(self) -> None:
        raise ConnectionError("down")


async def test_a_model_that_does_not_answer_is_not_asked_what_it_can_do() -> None:
    registry = models({"default": DownModelClient()})
    async with launch(config=admin_config(), registry=registry) as harness:
        overview = await get(await signed_in(harness), "overview")

    (model,) = overview["models"]
    assert (model["ready"], model["slots"], model["backend"]) == (False, None, "unknown")


# ---- the days


async def test_the_series_has_an_entry_for_every_day_oldest_first() -> None:
    clock = Clock()
    clock.ahead = -timedelta(days=2)
    async with launch(config=admin_config(), store=MemoryStore(now=clock.now)) as harness:
        ada = await harness.store.create_tenant("ada")
        session = await harness.store.create_session(ada.id, SessionConfig())
        await harness.store.append(session.id, run())
        clock.ahead = timedelta()
        await harness.store.append(session.id, run(1, 1))
        admin = await signed_in(harness)

        default = await get(admin, "series")
        three = await get(admin, "series?days=3")
        one = await get(admin, "series?days=1")
        year = await get(admin, "series?days=365")

    today = datetime.now(UTC).date()
    assert [len(answer["days"]) for answer in (default, three, one, year)] == [30, 3, 1, 365]
    assert [day["day"] for day in three["days"]] == [
        str(today - timedelta(days=back)) for back in (2, 1, 0)
    ]
    first, between, last = three["days"]
    assert first == {
        "day": first["day"],
        "active_users": 1,
        "new_users": 2,
        **NO_USAGE,
        "sessions": 1,
        "runs": 1,
        "completed": 1,
        "prompt_tokens": 100,
        "completion_tokens": 10,
    }
    assert between == {"day": between["day"], "active_users": 0, "new_users": 0, **NO_USAGE}
    assert (last["active_users"], last["runs"], last["sessions"]) == (1, 1, 0)
    assert one["days"] == [last]
    assert default["days"][-3:] == three["days"]


@pytest.mark.parametrize("days", ["0", "366", "-1", "a", "1.5", ""])
async def test_a_bad_number_of_days_is_refused(harness: Harness, days: str) -> None:
    admin = await signed_in(harness)

    response = await admin.get(f"/v1/admin/series?days={days}")

    assert response.status_code == 422
    assert response.json()["error"]["kind"] == "invalid_request"


# ---- the users


async def users_of(harness: Harness) -> None:
    """Besides the harness's tenant: Åsa, bea, Cleo and dan, made in that order. Who ran more
    used fewer tokens."""
    store = harness.store
    for name, email, runs, tokens_a_run in (
        ("Åsa", "asa@example.com", 3, 1000),
        ("bea", None, 0, 0),
        ("Cleo", "CLEO@Example.org", 1, 9000),
        ("dan", "d@example.com", 2, 3000),
    ):
        await asyncio.sleep(0.002)  # ids made within one millisecond are in no order
        tenant = await store.create_tenant(name, email=email)
        if runs:
            session = await store.create_session(tenant.id, SessionConfig())
            for _ in range(runs):
                await store.append(session.id, run(tokens_a_run, 0))


def names(page: dict[str, Any]) -> list[str]:
    return [user["name"] for user in page["users"]]


@pytest.mark.parametrize(
    ("query", "order"),
    [
        ("sort=name", ["bea", "Cleo", "dan", "first", "Åsa"]),
        ("sort=name&order=desc", ["Åsa", "first", "dan", "Cleo", "bea"]),
        ("sort=created", ["dan", "Cleo", "bea", "Åsa", "first"]),
        ("sort=created&order=asc", ["first", "Åsa", "bea", "Cleo", "dan"]),
        ("sort=runs", ["Åsa", "dan", "Cleo"]),
        ("sort=tokens", ["Cleo", "dan", "Åsa"]),
        ("", ["dan", "Cleo", "Åsa", "bea", "first"]),
        ("sort=last_active&order=asc", ["first", "bea", "Åsa", "Cleo", "dan"]),
    ],
)
async def test_the_users_are_sorted_as_asked(
    harness: Harness, query: str, order: list[str]
) -> None:
    await users_of(harness)
    admin = await signed_in(harness)

    page = await get(admin, f"users?{query}")

    assert names(page)[: len(order)] == order
    assert (page["total"], page["matching"], page["next_cursor"]) == (5, 5, None)


@pytest.mark.parametrize("sort", ["last_active", "name", "created", "runs", "tokens"])
@pytest.mark.parametrize("order", ["asc", "desc"])
async def test_the_pages_of_a_list_hold_every_user_once(
    harness: Harness, sort: str, order: str
) -> None:
    await users_of(harness)
    admin = await signed_in(harness)
    whole = names(await get(admin, f"users?sort={sort}&order={order}"))

    paged: list[str] = []
    cursor = ""
    for size in (2, 2, 1):
        page = await get(admin, f"users?sort={sort}&order={order}&limit=2{cursor}")
        assert len(page["users"]) == size
        paged += names(page)
        cursor = f"&cursor={page['next_cursor']}"

    assert paged == whole
    assert page["next_cursor"] is None


async def test_a_search_finds_names_and_emails_in_any_case(harness: Harness) -> None:
    await users_of(harness)
    admin = await signed_in(harness)

    async def found(q: str) -> tuple[int, list[str]]:
        page = (await admin.get("/v1/admin/users", params={"q": q, "sort": "name"})).json()
        assert page["total"] == 5
        return page["matching"], names(page)

    assert await found("åsa") == (1, ["Åsa"])
    assert await found("LEO@example.ORG") == (1, ["Cleo"])
    assert await found("@example.com") == (2, ["dan", "Åsa"])
    assert await found("E") == (4, ["bea", "Cleo", "dan", "Åsa"])
    assert await found("nobody") == (0, [])
    page = (await admin.get("/v1/admin/users", params={"q": "example", "limit": 1})).json()
    assert (page["matching"], len(page["users"])) == (3, 1)
    assert page["next_cursor"] is not None


async def test_a_user_of_the_list_has_these_fields(harness: Harness) -> None:
    ada = await harness.store.create_tenant("ada", email=ADA)
    session = await harness.store.create_session(ada.id, SessionConfig())
    await harness.store.append(session.id, run(), wake=True)
    await harness.store.create_api_key(ada.id)

    page = await get(await signed_in(harness), "users?q=ada")

    (user,) = page["users"]
    assert datetime.fromisoformat(user.pop("created_at")) == ada.created_at
    assert user == {
        "id": ada.id,
        "name": "ada",
        "email": ADA,
        "last_active_day": str(datetime.now(UTC).date()),
        "active_now": True,
        "sessions": 1,
        "keys": 1,
        "runs_30d": 1,
        "tokens_30d": 110,
    }


@pytest.mark.parametrize(
    "query",
    [
        "sort=email",
        "order=up",
        "limit=0",
        "limit=201",
        "limit=ten",
        "cursor=nonsense",
        "cursor=W10=",  # an empty list
        "cursor=Nw==",  # a number
        "cursor=" + "W1tb" * 3000,  # brackets nested too deep to read
        "q=" + "x" * 201,
    ],
)
async def test_a_bad_query_of_the_users_is_refused(harness: Harness, query: str) -> None:
    admin = await signed_in(harness)

    response = await admin.get(f"/v1/admin/users?{query}")

    assert response.status_code == 422
    assert response.json()["error"]["kind"] == "invalid_request"


@pytest.mark.parametrize(
    "told",
    [
        ["runs", "desc", 2**63, "ten_x"],  # more than a database's 64 bits
        ["name", "asc", "\ud800", "ten_x"],  # half of a pair, which UTF-8 cannot carry
        ["name", "asc", "ada", "ten_\udfff"],
        ["created", "desc", "yesterday", "ten_x"],
        ["created", "desc", "2026-01-01T00:00:00", "ten_x"],  # a time without its offset
    ],
)
async def test_a_cursor_with_a_value_no_database_can_take_is_refused(
    harness: Harness, told: list[Any]
) -> None:
    admin = await signed_in(harness)
    cursor = base64.urlsafe_b64encode(json.dumps(told).encode()).decode()

    response = await admin.get("/v1/admin/users", params={"sort": told[0], "cursor": cursor})

    assert response.status_code == 422


async def test_a_cursor_is_only_good_for_the_sorting_it_came_from(harness: Harness) -> None:
    await users_of(harness)
    admin = await signed_in(harness)
    cursor = (await get(admin, "users?sort=runs&limit=2"))["next_cursor"]

    for query in ("sort=name", "sort=tokens", "sort=runs&order=asc", ""):
        response = await admin.get(f"/v1/admin/users?{query}&cursor={cursor}")
        assert response.status_code == 422


async def test_one_user_comes_with_keys_and_the_last_30_days(harness: Harness) -> None:
    store = harness.store
    ada = await store.create_tenant("ada", email=ADA)
    key, secret = await store.create_api_key(ada.id, label="laptop")
    await store.resolve_api_key(secret)
    session = await store.create_session(ada.id, SessionConfig())
    await store.append(session.id, run())

    detail = await get(await signed_in(harness), f"users/{ada.id}")

    today = datetime.now(UTC).date()
    assert set(detail) == {"user", "keys", "days", "today"}
    assert (detail["user"]["id"], detail["user"]["keys"]) == (ada.id, 1)
    (listed,) = detail["keys"]
    assert datetime.fromisoformat(listed.pop("created_at")) == key.created_at
    assert listed == {"label": "laptop", "prefix": key.prefix, "last_used_on": str(today)}
    assert secret not in str(detail)
    assert [day["day"] for day in detail["days"]] == [
        str(today - timedelta(days=back)) for back in range(29, -1, -1)
    ]
    assert detail["days"][0] == {"day": detail["days"][0]["day"], **NO_USAGE}
    assert (detail["days"][-1]["runs"], detail["days"][-1]["prompt_tokens"]) == (1, 100)
    assert detail["today"] == {"tokens": 110, "runs": 1}


async def test_an_id_that_names_no_user_is_not_found(harness: Harness) -> None:
    admin = await signed_in(harness)

    response = await admin.get("/v1/admin/users/ten_missing")

    assert response.status_code == 404
    assert response.json() == {"error": {"kind": "not_found", "message": "no user ten_missing"}}


# ---- privacy


async def test_no_answer_holds_anything_a_user_or_a_model_wrote(harness: Harness) -> None:
    told = ("TITLE-7q", "SYSTEM-7q", "MESSAGE-7q", "ANSWER-7q", "THOUGHT-7q", "ARGUMENT-7q")
    told += ("OUTPUT-7q", "FILE-7q.txt", "CONTENT-7q", "NOTE-7q")
    title, system, message, answer, thought, argument, output, file, content, note = told
    call = ToolCall(call_id="c1", name="read_file", args={"path": argument})
    session = await harness.store.create_session(
        harness.tenant_id, SessionConfig(system_prompt=system), title=title
    )
    await harness.store.append(
        session.id,
        [
            UserMessage(message_id="m1", text=message),
            RunStarted(run_id="r"),
            ModelCompleted(call_id="c0", text=answer, reasoning=thought, raw=answer),
            ToolRequested(call=call),
            ToolCompleted(call_id="c1", ok=True, output=output),
        ],
        wake=True,
    )
    harness.sandboxes.workspaces[session.id] = {file: content.encode()}
    await harness.store.add_note(harness.tenant_id, note, written_by="model", limit=1)
    admin = await signed_in(harness)

    answers = [
        await admin.get(f"/v1/admin/{path}")
        for path in ("me", "overview", "series", "users", f"users/{harness.tenant_id}")
    ]

    assert all(answer.status_code == 200 for answer in answers)
    assert session.id in answers[1].text  # the session is there, and only its id and times
    for answer in answers:
        assert not [text for text in told if text in answer.text], answer.url
