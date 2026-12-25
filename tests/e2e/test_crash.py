"""A server process is killed with SIGKILL in the middle of work and started again."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path

from singletree.config import ServerConfig
from singletree.events import (
    Event,
    ModelFailed,
    ModelRequested,
    RunCompleted,
    RunStarted,
    ToolCompleted,
    ToolRequested,
    ToolStarted,
)

from .stack import (
    SLOW,
    WAIT_FOR_GO,
    Client,
    ServerProcess,
    config_for,
    free_port,
    holds,
    of,
    tool,
)

Start = Callable[[ServerConfig], Awaitable[ServerProcess]]

APPEND = "echo line >> log.txt"


def crash_config(directory: Path) -> ServerConfig:
    """A short lease, so the restarted server takes over the dead one's session soon."""
    return config_for(directory, port=free_port(), lease_s=3)


async def rest_of_the_run(server: ServerProcess, session_id: str, seen: list[Event]) -> list[Event]:
    """Reconnect the way a browser does after the server came back, read to the end of the
    run, and return the whole log: what was seen before the crash, then what came after."""
    async with Client(server.url) as client:
        async with client.stream(session_id, last_event_id=seen[-1].seq) as stream:
            await stream.until(RunCompleted)
        events = [*seen, *stream.events]
        assert [event.seq for event in events] == list(range(1, len(events) + 1))
        assert events == await client.replays(session_id)
    return events


async def test_a_run_survives_a_server_killed_during_a_model_call(
    tmp_path: Path, start: Start
) -> None:
    server = await start(crash_config(tmp_path))
    async with Client(server.url) as client:
        session_id = await client.create_session(model=SLOW)
        # The slow model proposes a call word by word. The comment makes that take some five
        # seconds, which is the time there is to kill the server in the middle of it.
        padding = " ".join(["slowly"] * 12)
        await client.say(session_id, tool("run", command=f"{APPEND}  # {padding}"))
        async with client.stream(session_id) as stream:
            await stream.until_delta("reasoning")  # the model has begun to propose the call
            await server.kill()
    seen = stream.events
    in_flight = seen[-1].data
    assert isinstance(in_flight, ModelRequested)

    await server.start()
    events = await rest_of_the_run(server, session_id, seen)

    (lost,) = of(events, ModelFailed)
    assert (lost.call_id, lost.error.kind) == (in_flight.call_id, "interrupted")
    assert len(of(events, RunStarted)) == 1
    (command,) = [r for r in of(events, ToolRequested) if r.origin == "model"]
    assert [s.attempt for s in of(events, ToolStarted) if s.call_id == command.call.call_id] == [1]
    assert of(events, RunCompleted)[0].final_text == "Done. The tool returned: exit code 0"
    log = server.workspace(session_id) / "log.txt"
    assert await asyncio.to_thread(log.read_text) == "line\n"


async def test_a_command_running_when_the_server_is_killed_is_not_run_again(
    tmp_path: Path, start: Start
) -> None:
    server = await start(crash_config(tmp_path))
    async with Client(server.url) as client:
        session_id = await client.create_session()
        await client.say(session_id, tool("run", command=f"{APPEND}; {WAIT_FOR_GO}"))
        async with client.stream(session_id) as stream:
            command = await stream.until(ToolRequested, lambda r: r.origin == "model")
            await stream.until(ToolStarted, lambda s: s.call_id == command.call.call_id)
            await holds(server.workspace(session_id) / "log.txt", "line\n")
            await server.kill()
    seen = stream.events
    # Whatever the kill left of the command ends here instead of waiting out its timeout.
    await asyncio.to_thread((server.workspace(session_id) / "go").touch)

    await server.start()
    events = await rest_of_the_run(server, session_id, seen)

    (result,) = [c for c in of(events, ToolCompleted) if c.call_id == command.call.call_id]
    assert result.ok is False
    assert result.error is not None
    assert result.error.kind == "interrupted"
    assert [s.attempt for s in of(events, ToolStarted) if s.call_id == command.call.call_id] == [1]
    (completed,) = of(events, RunCompleted)
    assert completed.status == "completed"
    assert completed.final_text.startswith("Done. The tool returned: The harness restarted")
    log = server.workspace(session_id) / "log.txt"
    assert await asyncio.to_thread(log.read_text) == "line\n"
