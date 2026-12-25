from __future__ import annotations

import asyncio
import time

from singletree.events import (
    MessageDelivered,
    ModelFailed,
    ModelRequested,
    RunCompleted,
    RunStarted,
    ToolCompleted,
    ToolRequested,
    ToolStarted,
    UserMessage,
)

from .stack import LONG_ANSWER, SLOW, WAIT_FOR_GO, Client, Server, of, seq_of, tool

LONG_ANSWER_S = 100  # what the slow model needs for LONG_ANSWER when nothing stops it
UNHURRIED = " ".join(f"word{n}" for n in range(1, 17))


def delivered(events: list, message_id: str) -> int:
    """The position where a message reached the model. Fails unless that happened once."""
    (delivery,) = [d for d in of(events, MessageDelivered) if d.message_id == message_id]
    return seq_of(events, delivery)


def posted(events: list, message_id: str) -> int:
    (message,) = [m for m in of(events, UserMessage) if m.message_id == message_id]
    return seq_of(events, message)


async def test_cancel_ends_a_slow_answer_at_once_and_the_next_message_starts_a_new_run(
    client: Client,
) -> None:
    session_id = await client.create_session(model=SLOW)
    async with client.stream(session_id) as stream:
        await client.say(session_id, LONG_ANSWER)
        await stream.until_delta()
        asked_at = time.monotonic()
        accepted = await client.http.post(f"/v1/sessions/{session_id}/cancel")
        cancelled = await stream.until(RunCompleted)
        took_s = time.monotonic() - asked_at

        await client.say(session_id, "!say back again")
        answered = await stream.until(RunCompleted)

    assert accepted.status_code == 202
    assert cancelled.status == "cancelled"
    assert took_s < LONG_ANSWER_S / 4
    (stopped,) = of(stream.events, ModelFailed)
    assert stopped.call_id == of(stream.events, ModelRequested)[0].call_id
    assert stopped.error.kind == "cancelled"
    assert (answered.status, answered.final_text) == ("completed", "back again")
    assert [run.run_id for run in of(stream.events, RunStarted)] == [
        cancelled.run_id,
        answered.run_id,
    ]
    await client.replays(session_id)


async def test_a_next_step_message_reaches_the_model_before_its_next_call(
    server: Server, client: Client
) -> None:
    session_id = await client.create_session()
    async with client.stream(session_id) as stream:
        first = await client.say(session_id, tool("run", command=f"{WAIT_FOR_GO}; echo ran"))
        command = await stream.until(ToolRequested, lambda r: r.origin == "model")
        await stream.until(ToolStarted, lambda s: s.call_id == command.call.call_id)
        steer = await client.say(session_id, "!say steered", delivery="next_step")
        await stream.until(UserMessage, lambda m: m.message_id == steer)
        await asyncio.to_thread((server.workspace(session_id) / "go").touch)
        completed = await stream.until(RunCompleted)

    events = stream.events
    (result,) = [c for c in of(events, ToolCompleted) if c.call_id == command.call.call_id]
    assert result.output == "exit code 0\nran"
    order = [
        posted(events, steer),
        seq_of(events, result),
        delivered(events, steer),
        seq_of(events, of(events, ModelRequested)[-1]),
    ]
    assert order == sorted(order)
    assert delivered(events, first) < posted(events, steer)
    assert len(of(events, RunStarted)) == 1
    assert (completed.status, completed.final_text) == ("completed", "steered")
    await client.replays(session_id)


async def test_an_interrupt_message_stops_the_model_call_in_flight_and_is_answered(
    client: Client,
) -> None:
    session_id = await client.create_session(model=SLOW)
    async with client.stream(session_id) as stream:
        first = await client.say(session_id, LONG_ANSWER)
        await stream.until_delta()
        asked_at = time.monotonic()
        urgent = await client.say(session_id, "!say stopped early", delivery="interrupt")
        completed = await stream.until(RunCompleted)
        took_s = time.monotonic() - asked_at

    events = stream.events
    in_flight, answering = of(events, ModelRequested)
    (stopped,) = of(events, ModelFailed)
    assert (stopped.call_id, stopped.error.kind) == (in_flight.call_id, "interrupted")
    order = [
        posted(events, urgent),
        seq_of(events, stopped),
        delivered(events, urgent),
        seq_of(events, answering),
    ]
    assert order == sorted(order)
    assert delivered(events, first) < seq_of(events, in_flight)
    assert len(of(events, RunStarted)) == 1
    assert (completed.status, completed.final_text) == ("completed", "stopped early")
    assert took_s < LONG_ANSWER_S / 4
    await client.replays(session_id)


async def test_an_after_turn_message_waits_for_the_run_to_end_and_starts_the_next(
    client: Client,
) -> None:
    session_id = await client.create_session(model=SLOW)
    async with client.stream(session_id) as stream:
        # Five seconds of answer on the slow model, so the second message arrives during it.
        first = await client.say(session_id, f"!say {UNHURRIED}")
        await stream.until_delta("reasoning")
        second = await client.say(session_id, "!say the second answer")
        earlier = await stream.until(RunCompleted)
        later = await stream.until(RunCompleted)

    events = stream.events
    assert posted(events, second) < seq_of(events, earlier) < delivered(events, second)
    assert delivered(events, first) < posted(events, second)
    assert not of(events, ModelFailed)
    assert earlier.final_text == UNHURRIED
    assert later.final_text == "the second answer"
    opened = [seq_of(events, run) for run in of(events, RunStarted)]
    assert len(opened) == 2
    assert seq_of(events, earlier) < opened[1] < delivered(events, second)
    await client.replays(session_id)
