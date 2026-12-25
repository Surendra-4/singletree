from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from singletree.config import Limits
from singletree.events import (
    ApprovalRequested,
    EventData,
    MessageDelivered,
    ModelCompleted,
    ProposedCall,
    RunStarted,
    ToolCall,
    ToolRequested,
    UserMessage,
)
from singletree.server.ratelimit import RateLimiter

from .harness import api_config, client_for, launch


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
