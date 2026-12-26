"""What one tenant may use in a day."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import httpx
import pytest

from singletree.config import Limits
from singletree.events import EventData, ModelCompleted, RunStarted, SessionConfig, Usage
from singletree.protocols import TenantUsage

from .harness import CountingStore, Harness, api_config, launch


def spent(prompt_tokens: int, completion_tokens: int) -> list[EventData]:
    """A run that has made one model call."""
    usage = Usage(prompt_tokens=prompt_tokens, completion_tokens=completion_tokens)
    return [RunStarted(run_id="r"), ModelCompleted(call_id="c", usage=usage)]


async def post(harness: Harness, session_id: str, **body: object) -> httpx.Response:
    return await harness.client.post(
        f"/v1/sessions/{session_id}/messages", json={"text": "go", **body}
    )


async def refusals(harness: Harness, quota: str) -> bool:
    metrics = (await harness.client.get("/metrics")).text
    return f'singletree_quota_refusals_total{{quota="{quota}"}} 1.0' in metrics


async def test_a_tenant_that_has_used_its_tokens_is_refused_until_the_next_day() -> None:
    limits = Limits(max_daily_tokens_per_tenant=1000, requests_per_minute=10_000)
    async with launch(config=api_config(limits=limits)) as harness:
        session_id = await harness.session()
        await harness.store.append(session_id, spent(900, 99))
        assert (await post(harness, session_id)).status_code == 202
        await harness.store.append(session_id, spent(1, 0))
        head = len(await harness.log(session_id))

        refused = await post(harness, session_id)

        now = datetime.now(UTC)
        assert refused.status_code == 429
        error = refused.json()["error"]
        assert error["kind"] == "daily_quota_used"
        midnight = f"{now.date() + timedelta(days=1)} 00:00 UTC"
        assert error["message"] == (
            "this tenant has used 1,000 tokens today and may use 1,000 a day; "
            f"it can send messages again from {midnight}"
        )
        left = datetime.combine(now.date() + timedelta(days=1), datetime.min.time(), UTC) - now
        assert int(refused.headers["retry-after"]) == pytest.approx(left.total_seconds(), abs=5)
        assert len(await harness.log(session_id)) == head
        assert await refusals(harness, "tokens")

        stranger = await harness.other_tenant()
        theirs = (await stranger.post("/v1/sessions")).json()["id"]
        other = await stranger.post(f"/v1/sessions/{theirs}/messages", json={"text": "go"})
        assert other.status_code == 202


async def test_a_tenant_that_has_started_its_runs_is_refused_in_every_session() -> None:
    limits = Limits(max_daily_runs_per_tenant=2, requests_per_minute=10_000)
    async with launch(config=api_config(limits=limits)) as harness:
        first, second = await harness.session(), await harness.session()
        await harness.store.append(first, spent(1, 1))
        assert (await post(harness, second)).status_code == 202
        await harness.store.append(second, spent(1, 1))

        refused = [
            await post(harness, first),
            await post(harness, second, delivery="next_step"),
            await post(harness, await harness.session()),
        ]

        assert [response.status_code for response in refused] == [429] * 3
        assert "has used 2 runs today and may use 2 a day" in refused[0].json()["error"]["message"]


async def test_deleting_a_session_gives_nothing_of_the_day_back() -> None:
    limits = Limits(max_daily_runs_per_tenant=1, requests_per_minute=10_000)
    async with launch(config=api_config(limits=limits)) as harness:
        used, other = await harness.session(), await harness.session()
        await harness.store.append(used, spent(1, 1))

        await harness.client.delete(f"/v1/sessions/{used}")

        assert (await post(harness, other)).status_code == 429


async def test_what_was_used_on_another_day_does_not_count() -> None:
    class Yesterday(CountingStore):
        """Everything it was told of happened a day ago."""

        async def read_usage(self, tenant_id: str, *, since: date, until: date) -> TenantUsage:
            day = timedelta(days=1)
            return await super().read_usage(tenant_id, since=since + day, until=until + day)

    limits = Limits(max_daily_runs_per_tenant=1, requests_per_minute=10_000)
    async with launch(config=api_config(limits=limits), store=Yesterday()) as harness:
        session_id = await harness.session()
        await harness.store.append(session_id, spent(1, 1))

        assert (await post(harness, session_id)).status_code == 202


async def test_a_repeated_message_gets_its_first_answer_after_the_day_is_used_up() -> None:
    limits = Limits(max_daily_runs_per_tenant=1, requests_per_minute=10_000)
    async with launch(config=api_config(limits=limits)) as harness:
        session_id = await harness.session()
        first = await post(harness, session_id, message_id="m1")
        await harness.store.append(session_id, spent(1, 1))

        repeated = await post(harness, session_id, message_id="m1")

        assert repeated.status_code == 202
        assert repeated.json() == first.json()


async def test_without_a_quota_nobody_looks_at_what_was_used() -> None:
    class Unasked(CountingStore):
        async def read_usage(self, tenant_id: str, *, since: date, until: date) -> TenantUsage:
            raise AssertionError("no quota is set")

    async with launch(store=Unasked()) as harness:
        record = await harness.store.create_session(harness.tenant_id, SessionConfig())
        await harness.store.append(record.id, spent(10**9, 10**9))

        assert (await post(harness, record.id)).status_code == 202
