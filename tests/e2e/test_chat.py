from __future__ import annotations

from singletree.events import Delta, Event, ModelCompleted, ModelRequested, RunCompleted

from .stack import SLOW, Client, eventually, of

RUN_OF_ONE_ANSWER = [
    "session.created",
    "user.message",
    "run.started",
    "message.delivered",
    "tool.requested",  # the harness lists the workspace before the first model call
    "tool.started",
    "tool.completed",
    "model.requested",
    "model.completed",
    "run.completed",
]


async def test_a_message_is_answered_and_the_answer_streams(client: Client) -> None:
    session_id = await client.create_session()
    async with client.stream(session_id) as stream:
        await client.say(session_id, "!say hello there world")
        completed = await stream.until(RunCompleted)

    assert [event.data.type for event in stream.events] == RUN_OF_ONE_ANSWER
    durable = [frame for frame in stream.frames if isinstance(frame.item, Event)]
    assert [frame.id for frame in durable] == list(range(1, len(RUN_OF_ONE_ANSWER) + 1))
    assert all(frame.id == frame.item.seq for frame in durable)

    # Live output has no id, belongs to the model call and arrives while the call is open.
    kinds = [
        frame.item.data.type if isinstance(frame.item, Event) else "delta"
        for frame in stream.frames
    ]
    during_call = kinds[kinds.index("model.requested") + 1 : kinds.index("model.completed")]
    assert set(during_call) == {"delta"}
    assert len(during_call) == len(stream.deltas)
    assert all(frame.id is None for frame in stream.frames if isinstance(frame.item, Delta))
    (requested,) = of(stream.events, ModelRequested)
    assert {delta.call_id for delta in stream.deltas} == {requested.call_id}
    assert stream.text() == "hello there world"
    assert stream.text("reasoning")
    assert (stream.deltas[-1].kind, stream.deltas[-1].text) == ("status", "done")

    assert (completed.status, completed.final_text) == ("completed", "hello there world")
    assert completed.verified is None
    assert await eventually(lambda: client.status(session_id), lambda s: s == "idle")
    await client.replays(session_id)


async def test_a_reader_that_reconnects_misses_nothing_and_sees_nothing_twice(
    client: Client,
) -> None:
    # Seven seconds of answer on the slow model: the reader is back long before it ends.
    words = " ".join(f"w{n}" for n in range(1, 25))
    session_id = await client.create_session(model=SLOW)
    await client.say(session_id, f"!say {words}")

    async with client.stream(session_id) as first:
        while len([d for d in first.deltas if d.kind == "text"]) < 3:
            await first.frame()
    last_seen = first.events[-1].seq
    assert isinstance(first.events[-1].data, ModelRequested)  # dropped in the middle of a call

    async with client.stream(session_id, last_event_id=last_seen) as second:
        await second.until(RunCompleted)

    seqs = [event.seq for event in (*first.events, *second.events)]
    assert seqs == list(range(1, len(seqs) + 1))
    assert [event.data for event in (*first.events, *second.events)] == [
        event.data for event in await client.log(session_id)
    ]
    # The text that was in flight when the reader came back is sent again, then the rest.
    assert second.text() == words
    assert second.text().startswith(first.text())
    (answer,) = of(second.events, ModelCompleted)
    assert answer.text == words
