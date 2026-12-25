from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import httpx
import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError
from starlette.types import Message

from singletree.config import Limits
from singletree.events import (
    Appended,
    ApprovalRequested,
    CancelRequested,
    Event,
    EventData,
    MessageDelivered,
    ModelCompleted,
    ProposedCall,
    RunStarted,
    SessionConfig,
    ToolCall,
    ToolRequested,
    UserMessage,
)
from singletree.server.ratelimit import RateLimiter
from singletree.server.state import FAILED_AUTH_PER_MINUTE, state_of
from singletree.store.memory import MemoryStore

from .harness import Harness, api_config, client_for, launch
from .sse import get_scope, open_stream


class Clock:
    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now


# ---- the token bucket


def test_a_bucket_allows_a_burst_then_says_how_long_to_wait() -> None:
    clock = Clock()
    limiter = RateLimiter(120, monotonic=clock)

    assert [limiter.take("k") for _ in range(120)] == [0.0] * 120
    assert limiter.take("k") == pytest.approx(0.5)

    clock.now += 0.25
    assert limiter.take("k") == pytest.approx(0.25)
    clock.now += 0.25
    assert limiter.take("k") == 0.0
    assert limiter.take("k") == pytest.approx(0.5)


def test_buckets_are_per_key_and_never_hold_more_than_a_minute() -> None:
    clock = Clock()
    limiter = RateLimiter(2, monotonic=clock)

    assert [limiter.take("a") for _ in range(3)] == [0.0, 0.0, pytest.approx(30.0)]
    assert limiter.take("b") == 0.0

    clock.now += 3_600
    assert [limiter.take("a") for _ in range(3)] == [0.0, 0.0, pytest.approx(30.0)]


def test_a_refused_request_does_not_push_the_wait_back() -> None:
    clock = Clock()
    limiter = RateLimiter(60, monotonic=clock)
    for _ in range(60):
        limiter.take("k")

    waits = []
    for _ in range(4):
        waits.append(limiter.take("k"))
        clock.now += 0.2

    assert waits == pytest.approx([1.0, 0.8, 0.6, 0.4])


def test_idle_keys_are_forgotten() -> None:
    clock = Clock()
    limiter = RateLimiter(60, monotonic=clock)
    for key in ("a", "b", "c"):
        limiter.take(key)

    clock.now += 61
    limiter.take("a")

    assert set(limiter._buckets) == {"a"}


@given(
    per_minute=st.integers(min_value=1, max_value=600),
    gaps=st.lists(st.floats(min_value=0, max_value=5), min_size=1, max_size=200),
)
def test_no_window_of_a_minute_admits_more_than_two_bursts(
    per_minute: int, gaps: list[float]
) -> None:
    """A full bucket plus a minute of refill bounds what any 60 seconds can let through."""
    clock = Clock()
    limiter = RateLimiter(per_minute, monotonic=clock)
    admitted = []
    for gap in gaps:
        clock.now += gap
        if limiter.take("k") == 0.0:
            admitted.append(clock.now)

    for start in admitted:
        in_window = [t for t in admitted if start <= t < start + 60]
        assert len(in_window) <= 2 * per_minute


# ---- over HTTP


async def test_requests_over_the_rate_get_429_with_retry_after() -> None:
    limits = Limits(requests_per_minute=3)
    async with launch(config=api_config(limits=limits)) as harness:
        responses = [await harness.client.get("/v1/sessions") for _ in range(4)]
        _, other_secret = await harness.store.create_api_key(harness.tenant_id, label="second")
        other_key = await client_for(harness.app, other_secret).get("/v1/sessions")

    assert [r.status_code for r in responses] == [200, 200, 200, 429]
    refused = responses[-1]
    assert refused.json()["error"]["kind"] == "rate_limited"
    assert 1 <= int(refused.headers["retry-after"]) <= 20
    assert other_key.status_code == 200


async def test_requests_without_a_valid_key_are_limited_per_client_address(
    harness: Harness,
) -> None:
    def client_at(address: str, secret: str) -> httpx.AsyncClient:
        transport = httpx.ASGITransport(app=harness.app, client=(address, 50_000))
        headers = {"Authorization": f"Bearer {secret}"}
        return httpx.AsyncClient(transport=transport, base_url="http://test", headers=headers)

    stuck = client_at("203.0.113.9", "st_a-key-that-was-revoked")
    responses = [await stuck.get("/v1/sessions") for _ in range(FAILED_AUTH_PER_MINUTE + 2)]
    behind_the_same_address = await client_at("203.0.113.9", harness.secret).get("/v1/sessions")
    elsewhere = await client_at("203.0.113.10", "st_another-bad-key").get("/v1/sessions")

    statuses = [response.status_code for response in responses]
    assert statuses == [401] * FAILED_AUTH_PER_MINUTE + [429, 429]
    refused = responses[-1]
    assert refused.json()["error"]["kind"] == "auth_rate_limited"
    assert 1 <= int(refused.headers["retry-after"]) <= 60 / FAILED_AUTH_PER_MINUTE
    assert behind_the_same_address.status_code == 200
    assert elsewhere.status_code == 401


async def test_health_and_metrics_are_not_rate_limited() -> None:
    limits = Limits(requests_per_minute=1)
    async with launch(config=api_config(limits=limits)) as harness:
        statuses = [(await harness.client.get("/healthz")).status_code for _ in range(5)]
        statuses += [(await harness.client.get("/metrics")).status_code for _ in range(5)]

    assert statuses == [200] * 10


async def test_a_tenant_at_its_active_session_cap_gets_429_with_retry_after() -> None:
    limits = Limits(max_active_sessions_per_tenant=2, requests_per_minute=10_000)
    async with launch(config=api_config(limits=limits)) as harness:
        first, second, third = [await harness.session() for _ in range(3)]
        stranger = await harness.other_tenant()
        theirs = (await stranger.post("/v1/sessions")).json()["id"]

        async def post(session_id: str) -> int:
            url = f"/v1/sessions/{session_id}/messages"
            return (await harness.client.post(url, json={"text": "go"})).status_code

        assert await post(first) == 202
        assert await post(second) == 202
        refused = await harness.client.post(f"/v1/sessions/{third}/messages", json={"text": "go"})
        assert refused.status_code == 429
        assert refused.json()["error"]["kind"] == "too_many_active_sessions"
        assert int(refused.headers["retry-after"]) >= 1
        assert len(await harness.log(third)) == 1

        assert await post(first) == 202  # already working: no new active session
        other = await stranger.post(f"/v1/sessions/{theirs}/messages", json={"text": "go"})
        assert other.status_code == 202

        (finished,) = await harness.store.claim("w1", lease_s=30, limit=1)
        await harness.store.release(finished, "w1", seen_seq=10)
        assert await post(third) == 202


# ---- sessions and streams per tenant


async def test_a_tenant_at_its_session_limit_cannot_create_fork_or_import_another() -> None:
    limits = Limits(max_sessions_per_tenant=3, requests_per_minute=10_000)
    ndjson = {"Content-Type": "application/x-ndjson"}
    async with launch(config=api_config(limits=limits)) as harness:
        first = await harness.session()
        exported = (await harness.client.get(f"/v1/sessions/{first}/export")).text
        created = await harness.client.post("/v1/sessions")
        forked = await harness.client.post(f"/v1/sessions/{first}/fork", json={"at_seq": 1})
        assert (created.status_code, forked.status_code) == (201, 201)

        refused = [
            await harness.client.post("/v1/sessions"),
            await harness.client.post(f"/v1/sessions/{first}/fork", json={"at_seq": 1}),
            await harness.client.post("/v1/sessions/import", content=exported, headers=ndjson),
        ]
        stranger = await harness.other_tenant()
        theirs = await stranger.post("/v1/sessions/import", content=exported, headers=ndjson)

        for response in refused:
            assert response.status_code == 429
            assert response.json()["error"]["kind"] == "too_many_sessions"
            assert int(response.headers["retry-after"]) >= 1
        assert theirs.status_code == 201
        assert await harness.store.count_sessions(harness.tenant_id) == 3
        assert harness.sandboxes.clones == [(first, None, forked.json()["id"], harness.tenant_id)]

        await harness.client.delete(f"/v1/sessions/{created.json()['id']}")
        assert (await harness.client.post("/v1/sessions")).status_code == 201


def streams_open(harness: Harness) -> tuple[dict[str, int], float]:
    """The streams the server counts as open: per tenant, and as its metric reports them."""
    state = state_of(harness.app)
    return dict(state.open_streams), state.metrics.stream_connections._value.get()


async def test_a_tenant_at_its_stream_limit_cannot_open_another() -> None:
    limits = Limits(max_streams_per_tenant=2, requests_per_minute=10_000)
    async with launch(config=api_config(limits=limits)) as harness:
        url = f"/v1/sessions/{await harness.session()}/stream"
        stranger = await harness.store.create_tenant("other")
        _, their_secret = await harness.store.create_api_key(stranger.id)
        their_session = await harness.store.create_session(stranger.id, SessionConfig())
        their_url = f"/v1/sessions/{their_session.id}/stream"

        async with (
            open_stream(harness.app, url, secret=harness.secret) as first,
            open_stream(harness.app, url, secret=harness.secret) as second,
        ):
            assert (first.status, second.status) == (200, 200)
            async with open_stream(harness.app, url, secret=harness.secret) as third:
                assert third.status == 429
                assert third.headers["retry-after"] == "5"
                assert b"too_many_streams" in await third.body()
            async with open_stream(harness.app, their_url, secret=their_secret) as theirs:
                assert theirs.status == 200
                assert streams_open(harness) == ({harness.tenant_id: 2, stranger.id: 1}, 3.0)

        # Both of the tenant's streams were closed by their clients.
        assert streams_open(harness) == ({}, 0.0)
        async with open_stream(harness.app, url, secret=harness.secret) as again:
            assert again.status == 200


async def test_a_refused_stream_takes_no_place() -> None:
    limits = Limits(max_streams_per_tenant=1, requests_per_minute=10_000)
    async with launch(config=api_config(limits=limits)) as harness:
        url = f"/v1/sessions/{await harness.session()}/stream"

        for secret, headers in ((None, None), (harness.secret, {"Last-Event-ID": "soon"})):
            async with open_stream(harness.app, url, secret=secret, headers=headers) as refused:
                assert refused.status in (401, 422)
        async with open_stream(harness.app, "/v1/sessions/ses_none/stream", secret=harness.secret):
            pass

        assert streams_open(harness) == ({}, 0.0)


async def test_a_stream_the_server_ends_gives_its_place_back(harness: Harness) -> None:
    url = f"/v1/sessions/{await harness.session()}/stream"

    async with open_stream(harness.app, url, secret=harness.secret) as stream:
        await stream.frame()
        assert streams_open(harness) == ({harness.tenant_id: 1}, 1.0)
        state_of(harness.app).draining.set()
        assert await stream.ended()

    assert streams_open(harness) == ({}, 0.0)


class FailingStore(MemoryStore):
    """A store that breaks, on request, the next time a log is read."""

    broken = False

    async def read(
        self, session_id: str, *, after_seq: int = 0, limit: int | None = None
    ) -> list[Event]:
        if self.broken:
            raise RuntimeError("the disk is gone")
        return list(await super().read(session_id, after_seq=after_seq, limit=limit))


async def test_a_stream_that_fails_gives_its_place_back() -> None:
    store = FailingStore()
    async with launch(store=store) as harness:
        session_id = await harness.session()
        url = f"/v1/sessions/{session_id}/stream"

        streaming = open_stream(harness.app, url, secret=harness.secret)
        stream = await streaming.__aenter__()
        await stream.frame()
        store.broken = True
        stored = await harness.store.append(session_id, [CancelRequested()])
        await harness.bus.publish(session_id, Appended(seq=stored[-1].seq))
        for _ in range(50):  # turns of the loop for the stream to read the log and fail
            if streams_open(harness) == ({}, 0.0):
                break
            await asyncio.sleep(0)
        with pytest.raises(RuntimeError, match="the disk is gone"):
            await streaming.__aexit__(None, None, None)

        assert streams_open(harness) == ({}, 0.0)


async def test_a_stream_whose_client_left_before_it_began_gives_its_place_back(
    harness: Harness,
) -> None:
    """Nothing was sent, so the frames were never started and cannot do the giving back."""
    url = f"/v1/sessions/{await harness.session()}/stream"

    requested = False

    async def receive() -> Message:
        nonlocal requested
        if requested:
            await asyncio.Event().wait()  # connected for good, as far as the server can tell
        requested = True
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: Message) -> None:
        raise OSError("the client is gone")

    with pytest.raises(OSError, match="the client is gone"):
        await harness.app(get_scope(url, secret=harness.secret), receive, send)

    assert streams_open(harness) == ({}, 0.0)
    async with harness.bus.subscribe("ses_any"):
        pass  # and no subscription was left behind to hold the bus


# ---- request bodies


async def test_a_declared_body_over_the_limit_is_413_before_it_is_read() -> None:
    limits = Limits(max_message_chars=100, requests_per_minute=10_000)
    async with launch(config=api_config(limits=limits)) as harness:
        session_id = await harness.session()

        response = await harness.client.post(
            f"/v1/sessions/{session_id}/messages", json={"text": "x" * 100_000}
        )

        assert response.status_code == 413
        assert response.json()["error"]["kind"] == "body_too_large"
        assert len(await harness.log(session_id)) == 1


async def test_a_streamed_body_over_the_limit_is_413() -> None:
    limits = Limits(max_message_chars=100, requests_per_minute=10_000)

    async def chunks() -> AsyncIterator[bytes]:
        yield b'{"text": "'
        for _ in range(100):
            yield b"x" * 1_000
        yield b'"}'

    async with launch(config=api_config(limits=limits)) as harness:
        session_id = await harness.session()

        response = await harness.client.post(
            f"/v1/sessions/{session_id}/messages",
            content=chunks(),
            headers={"Content-Type": "application/json"},
        )

        assert "content-length" not in response.request.headers
        assert response.status_code == 413
        assert response.json()["error"]["kind"] == "body_too_large"
        assert len(await harness.log(session_id)) == 1


# ---- the length of a session


def test_the_event_limit_of_a_session_is_20000_and_cannot_be_switched_off() -> None:
    assert Limits().max_session_events == 20_000
    with pytest.raises(ValidationError):
        Limits(max_session_events=0)


@pytest.mark.parametrize("delivery", ["after_turn", "next_step", "interrupt"])
async def test_a_session_at_its_event_limit_takes_no_more_messages(delivery: str) -> None:
    limits = Limits(max_session_events=4, requests_per_minute=10_000)
    async with launch(config=api_config(limits=limits)) as harness:
        session_id = await harness.session([UserMessage(message_id="m1", text="one")])
        url = f"/v1/sessions/{session_id}/messages"

        for text in ("two", "three"):
            accepted = await harness.client.post(url, json={"text": text, "delivery": delivery})
            assert accepted.status_code == 202
        refused = await harness.client.post(url, json={"text": "four", "delivery": delivery})

        assert refused.status_code == 409
        error = refused.json()["error"]
        assert error["kind"] == "session_full"
        assert "event limit of 4" in error["message"]
        assert "start a new session" in error["message"]
        assert len(await harness.log(session_id)) == 4


async def test_a_repeated_message_gets_its_first_answer_though_the_session_filled_up_since() -> (
    None
):
    """The message id is an idempotency key. A client whose first answer was lost repeats the
    message, and must not be told to start a new session for a message that was taken."""
    limits = Limits(max_session_events=3, requests_per_minute=10_000)
    async with launch(config=api_config(limits=limits)) as harness:
        session_id = await harness.session()
        url = f"/v1/sessions/{session_id}/messages"
        first = await harness.client.post(url, json={"text": "one", "message_id": "m1"})
        await harness.client.post(url, json={"text": "two", "message_id": "m2"})
        await harness.a_worker_was_woken()  # forget the two that were accepted

        again = await harness.client.post(url, json={"text": "one", "message_id": "m1"})
        new = await harness.client.post(url, json={"text": "three", "message_id": "m3"})
        unnamed = await harness.client.post(url, json={"text": "three"})

        assert first.status_code == 202
        assert (again.status_code, again.json()) == (202, first.json())
        assert again.json() == {"message_id": "m1", "seq": 2}
        for refused in (new, unnamed):
            assert refused.status_code == 409
            assert refused.json()["error"]["kind"] == "session_full"
        assert len(await harness.log(session_id)) == 3
        assert not await harness.a_worker_was_woken()


async def test_a_run_in_a_full_session_can_still_be_answered_and_cancelled() -> None:
    """The limit stops new work, not the run in progress: that one may finish."""
    listing = ToolCall(call_id="c1", name="run", args={"command": "ls"})
    waiting: list[EventData] = [
        UserMessage(message_id="m1", text="list the files"),
        RunStarted(run_id="r1"),
        MessageDelivered(message_id="m1"),
        ModelCompleted(call_id="g1", calls=(ProposedCall(call=listing),)),
        ToolRequested(call=listing, decision="ask"),
        ApprovalRequested(call_id="c1", summary="run: ls"),
    ]
    limits = Limits(max_session_events=7, requests_per_minute=10_000)
    async with launch(config=api_config(limits=limits)) as harness:
        session_id = await harness.session(waiting)
        url = f"/v1/sessions/{session_id}"

        message = await harness.client.post(f"{url}/messages", json={"text": "more"})
        approval = await harness.client.post(
            f"{url}/approvals", json={"call_id": "c1", "decision": "allow"}
        )
        cancel = await harness.client.post(f"{url}/cancel")

        assert message.status_code == 409
        assert (approval.status_code, cancel.status_code) == (202, 202)
        assert len(await harness.log(session_id)) == 9


async def test_a_message_is_refused_for_what_is_wrong_with_it_before_what_passes_with_time() -> (
    None
):
    """Its checks (422), then the session's event limit (409), then the tenant's cap (429):
    a client told to wait must not find, after waiting, that the message could never go."""
    limits = Limits(
        max_session_events=2,
        max_active_sessions_per_tenant=1,
        max_check_timeout_s=10,
        requests_per_minute=10_000,
    )
    async with launch(config=api_config(limits=limits)) as harness:
        busy, idle = await harness.session(), await harness.session()
        full = await harness.session([UserMessage(message_id="m1", text="one")])
        slow_check = [{"name": "tests", "command": "true", "timeout_s": 99}]

        async def post(session_id: str, **more: object) -> tuple[int, str]:
            url = f"/v1/sessions/{session_id}/messages"
            answer = await harness.client.post(url, json={"text": "go", **more})
            return answer.status_code, answer.json().get("error", {}).get("kind", "")

        assert await post(busy) == (202, "")  # the tenant is at its cap from here on
        assert await post(full, checks=slow_check) == (422, "invalid_request")
        assert await post(full) == (409, "session_full")
        assert await post(idle) == (429, "too_many_active_sessions")
