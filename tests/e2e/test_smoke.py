"""`singletree smoke` against a whole server. The command runs its own event loop, so it gets a
thread, and the server answers it from the test's loop."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from singletree import cli
from singletree.config import EndpointConfig

from .stack import Client, Server, config_for, free_port, serving

STEPS = [
    "health",
    "readiness",
    "create a session",
    "post a message",
    "wait for the run",
    "read the events back",
    "delete the session",
]


async def smoke(server: Server, *options: str) -> int:
    return await asyncio.to_thread(cli.main, ["smoke", "--url", server.url, *options])


def steps(output: str) -> list[str]:
    """The names of the steps that worked, from lines like `ok  health (0.01 s)`."""
    return [
        line.removeprefix("ok  ").rpartition(" (")[0]
        for line in output.splitlines()
        if line.startswith("ok  ")
    ]


async def test_a_working_deployment_passes_every_step_and_keeps_no_session(
    server: Server, client: Client, capsys: pytest.CaptureFixture[str]
) -> None:
    assert await smoke(server) == 0

    printed = capsys.readouterr().out
    assert steps(printed) == STEPS
    assert len(printed.splitlines()) == len(STEPS)
    assert (await client.http.get("/v1/sessions")).json()["sessions"] == []


async def test_a_deployment_with_keys_is_checked_with_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    async with serving(config_for(tmp_path, auth="api_key")) as server:
        assert await smoke(server, "--key", await server.key("operator")) == 0
        assert steps(capsys.readouterr().out) == STEPS

        assert await smoke(server) == 1
        refused = capsys.readouterr()

    assert steps(refused.out) == STEPS[:2]
    assert "create a session: POST" in refused.err
    assert "answered 401" in refused.err


async def test_the_first_step_that_fails_is_the_last_and_says_what_is_wrong(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    nobody = EndpointConfig(
        name="default",
        base_url=f"http://127.0.0.1:{free_port()}/v1",
        model="default",
        backend="llamacpp",
    )
    async with serving(config_for(tmp_path, endpoints=(nobody,))) as server:
        assert await smoke(server) == 1

    captured = capsys.readouterr()
    assert steps(captured.out) == ["health"]
    assert "readiness: " in captured.err
    assert '"model:default":false' in captured.err


async def test_a_run_that_takes_too_long_fails_and_its_session_is_deleted(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    slow = EndpointConfig(
        name="default", base_url="http://unused", model="scripted:1tps", backend="scripted"
    )
    async with serving(config_for(tmp_path, endpoints=(slow,))) as server:
        assert await smoke(server, "--timeout-s", "0.5") == 1
        async with Client(server.url) as client:
            left = (await client.http.get("/v1/sessions")).json()["sessions"]

    captured = capsys.readouterr()
    assert steps(captured.out) == STEPS[:4]
    assert "wait for the run: the run had not ended after 0.5 s" in captured.err
    assert left == []


async def test_a_server_that_is_not_there_fails_the_first_step(
    capsys: pytest.CaptureFixture[str],
) -> None:
    arguments = ["smoke", "--url", f"http://127.0.0.1:{free_port()}"]

    assert await asyncio.to_thread(cli.main, arguments) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "health: " in captured.err
