from __future__ import annotations

import asyncio
from datetime import date
from pathlib import Path

import pytest

from singletree.config import Limits
from singletree.events import ModelCompleted, ModelFailed, RunCompleted

from .stack import LONG_ANSWER, SLOW, Client, Server, config_for, eventually, of, serving, tool


@pytest.mark.parametrize("how", ["cancel", "interrupt"])
async def test_an_answer_that_its_reader_cuts_off_counts_as_far_as_it_was_read(
    server: Server, client: Client, how: str
) -> None:
    """Or a daily limit on tokens would bind nobody who cuts each answer off before its end."""
    session_id = await client.create_session(model=SLOW)
    async with client.stream(session_id) as stream:
        await client.say(session_id, LONG_ANSWER)
        for _ in range(3):
            await stream.until_delta()
        if how == "cancel":
            await client.http.post(f"/v1/sessions/{session_id}/cancel")
        else:
            await client.say(session_id, "!say ok", delivery="interrupt")
        await stream.until(ModelFailed)
        await stream.until(RunCompleted)

    tenant_id = (await client.http.get(f"/v1/sessions/{session_id}")).json()["tenant_id"]
    used = await server.runtime.store.read_usage(tenant_id, since=date.min, until=date.max)
    answered = [step.usage for step in of(stream.events, ModelCompleted)]
    prompt = used.prompt_tokens - sum(usage.prompt_tokens for usage in answered)
    completion = used.completion_tokens - sum(usage.completion_tokens for usage in answered)
    assert prompt > len(LONG_ANSWER) / 8
    assert 3 <= completion < 40
    await client.replays(session_id)


async def test_a_tenant_that_has_used_up_its_day_gets_429_and_a_fork_of_its_work_costs_nothing(
    tmp_path: Path,
) -> None:
    limits = Limits(max_daily_runs_per_tenant=2, requests_per_minute=100_000)
    async with (
        serving(config_for(tmp_path, limits=limits)) as server,
        Client(server.url) as client,
    ):
        first = await client.create_session()
        await client.ask(first, tool("write_file", path="f.txt", content="1\n"))
        log = await client.ask(first, "!say second")
        forked = await client.http.post(f"/v1/sessions/{first}/fork", json={"at_seq": len(log)})

        refused = await client.http.post(
            f"/v1/sessions/{forked.json()['id']}/messages", json={"text": "!say third"}
        )

        assert refused.status_code == 429
        assert refused.json()["error"]["kind"] == "daily_quota_used"
        used = await server.runtime.store.read_usage(
            forked.json()["tenant_id"], since=date.min, until=date.max
        )
        assert (used.sessions, used.runs, used.completed) == (2, 2, 2)
        steps = [step.usage for step in of(log, ModelCompleted)]
        assert used.prompt_tokens == sum(usage.prompt_tokens for usage in steps) > 0
        assert used.completion_tokens == sum(usage.completion_tokens for usage in steps) > 0


async def test_requests_over_the_rate_limit_get_429_with_retry_after(tmp_path: Path) -> None:
    limits = Limits(requests_per_minute=5)
    async with (
        serving(config_for(tmp_path, limits=limits)) as server,
        Client(server.url) as client,
    ):
        answers = [await client.http.get("/v1/meta") for _ in range(6)]

    assert [answer.status_code for answer in answers] == [200, 200, 200, 200, 200, 429]
    assert answers[-1].json()["error"]["kind"] == "rate_limited"
    assert int(answers[-1].headers["retry-after"]) >= 1


async def test_a_tenant_at_its_cap_of_active_sessions_gets_429_until_one_finishes(
    tmp_path: Path,
) -> None:
    limits = Limits(max_active_sessions_per_tenant=1, requests_per_minute=100_000)
    async with (
        serving(config_for(tmp_path, limits=limits)) as server,
        Client(server.url) as client,
    ):
        busy = await client.create_session(model=SLOW)
        other = await client.create_session()
        message = {"text": "!say my turn"}
        async with client.stream(busy) as stream:
            await client.say(busy, LONG_ANSWER)
            await stream.until_delta()

            refused = await client.http.post(f"/v1/sessions/{other}/messages", json=message)

            assert refused.status_code == 429
            assert refused.json()["error"]["kind"] == "too_many_active_sessions"
            assert int(refused.headers["retry-after"]) >= 1
            assert len(await client.log(other)) == 1

            await client.http.post(f"/v1/sessions/{busy}/cancel")
            await stream.until(RunCompleted)

        await eventually(
            lambda: client.http.post(f"/v1/sessions/{other}/messages", json=message),
            lambda answer: answer.status_code == 202,
        )
        (completed,) = of(await client.finished(other), RunCompleted)
        assert completed.final_text == "my turn"


async def test_forks_of_a_working_session_wait_until_their_tenant_is_under_its_cap(
    tmp_path: Path,
) -> None:
    """A fork inside a run wakes a worker to close that run. However many a tenant makes, they
    queue behind its cap like any other work, instead of each taking a worker at once."""
    limits = Limits(max_active_sessions_per_tenant=1, requests_per_minute=100_000)
    async with (
        serving(config_for(tmp_path, limits=limits)) as server,
        Client(server.url) as client,
    ):
        busy = await client.create_session(model=SLOW)
        async with client.stream(busy) as stream:
            await client.say(busy, LONG_ANSWER)
            await stream.until_delta()
            at_seq = len(await client.log(busy))
            forks = []
            for _ in range(3):
                created = await client.http.post(
                    f"/v1/sessions/{busy}/fork", json={"at_seq": at_seq}
                )
                assert created.status_code == 201, created.text
                forks.append(created.json()["id"])

            for _ in range(10):  # long enough for an idle worker to have taken them
                await asyncio.sleep(0.05)
                assert await client.status(busy) == "running"
                assert [await client.status(fork) for fork in forks] == ["queued"] * 3

            await client.http.post(f"/v1/sessions/{busy}/cancel")
            await stream.until(RunCompleted)

        for fork in forks:
            (cut_short,) = of(await client.finished(fork), RunCompleted)
            assert cut_short.status == "cancelled"
        await eventually(
            lambda: asyncio.gather(*(client.status(fork) for fork in forks)),
            lambda statuses: statuses == ["idle"] * 3,
        )
