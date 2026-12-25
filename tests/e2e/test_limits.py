from __future__ import annotations

from pathlib import Path

from singletree.config import Limits
from singletree.events import RunCompleted

from .stack import LONG_ANSWER, SLOW, Client, config_for, eventually, of, serving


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
