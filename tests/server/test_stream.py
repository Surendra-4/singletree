from __future__ import annotations

import asyncio
import contextlib

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from singletree.events import Appended, Delta, ModelCompleted, UserMessage
from singletree.server import history
from singletree.server import stream as stream_module
from singletree.server.state import state_of

from .harness import Harness, RacingStore, launch
from .sse import Stream, open_stream


def messages(count: int) -> list[UserMessage]:
    return [UserMessage(message_id=f"m{i}", text=f"message {i}") for i in range(1, count + 1)]


async def append(harness: Harness, session_id: str, message_id: str) -> int:
    """Append one event the way every writer does: store first, then the bus."""
    stored = await harness.store.append(session_id, [UserMessage(message_id=message_id, text="x")])
    await harness.bus.publish(session_id, Appended(seq=stored[-1].seq))
    return stored[-1].seq


STREAM_STEPS = ["store", "announce", "lose", "turn", "read", "reconnect"]


@settings(max_examples=50, deadline=None)
@given(steps=st.lists(st.sampled_from(STREAM_STEPS), max_size=60))
async def test_no_interleaving_of_writes_and_reconnects_loses_or_repeats_an_event(
    steps: list[str],
) -> None:
    """A writer stores, then announces, and the bus may lose an announcement; a reader reads
    what has arrived or drops the connection and resumes from the last id it processed.
    Whatever the order, once the head is announced the reader has every seq exactly once."""
    async with launch() as harness, contextlib.AsyncExitStack() as connection:
        session_id = await harness.session()
        seen: list[int | None] = []
        unannounced: list[int] = []

        async def connect() -> Stream:
            headers = {"Last-Event-ID": str(seen[-1])} if seen else None
            return await connection.enter_async_context(
                open_stream(
                    harness.app,
                    f"/v1/sessions/{session_id}/stream",
                    secret=harness.secret,
                    headers=headers,
                )
            )

        stream = await connect()
        for number, step in enumerate(steps):
            if step == "store":
                message = UserMessage(message_id=f"m{number}", text="x")
                unannounced.append((await harness.store.append(session_id, [message]))[-1].seq)
            elif step == "announce" and unannounced:
                await harness.bus.publish(session_id, Appended(seq=unannounced.pop(0)))
            elif step == "lose" and unannounced:
                unannounced.pop(0)
            elif step == "turn":
                await asyncio.sleep(0)
            elif step == "read":
                seen += [frame.id for frame in stream.arrived()]
            elif step == "reconnect":
                await connection.aclose()
                stream = await connect()

        head = len(await harness.store.read(session_id))
        await harness.bus.publish(session_id, Appended(seq=head))
        while len(seen) < head:
            seen.append((await stream.frame()).id)

        assert seen == list(range(1, head + 1))
        assert await stream.silent()


async def open_streams(harness: Harness) -> str:
    text = (await harness.client.get("/metrics")).text
    return next(
        line.split()[1]
        for line in text.splitlines()
        if line.startswith("singletree_stream_connections ")
    )


async def test_the_stream_replays_the_log_as_sse_frames(harness: Harness) -> None:
    session_id = await harness.session(messages(2))
    stored = await harness.store.read(session_id)

    async with open_stream(
        harness.app, f"/v1/sessions/{session_id}/stream", secret=harness.secret
    ) as stream:
        frames = await stream.frames(3)

        assert stream.status == 200
        assert stream.headers["content-type"].startswith("text/event-stream")
        assert stream.headers["cache-control"] == "no-cache"
        assert [f.event for f in frames] == ["event", "event", "event"]
        assert [f.id for f in frames] == [1, 2, 3]
        assert [f.data for f in frames] == [e.model_dump(mode="json") for e in stored]
        assert await stream.silent()


async def test_the_stream_replays_only_what_follows_the_cursor(harness: Harness) -> None:
    session_id = await harness.session(messages(4))

    async with open_stream(
        harness.app, f"/v1/sessions/{session_id}/stream?after=3", secret=harness.secret
    ) as stream:
        assert [f.id for f in await stream.frames(2)] == [4, 5]
        assert await stream.silent()


async def test_the_stream_follows_new_events(harness: Harness) -> None:
    session_id = await harness.session()

    async with open_stream(
        harness.app, f"/v1/sessions/{session_id}/stream?after=1", secret=harness.secret
    ) as stream:
        assert await stream.silent()
        posted = await harness.client.post(
            f"/v1/sessions/{session_id}/messages", json={"text": "hello", "message_id": "m1"}
        )
        frame = await stream.frame()

        assert frame.event == "event"
        assert frame.id == posted.json()["seq"] == 2
        assert frame.data["data"] == {
            "type": "user.message",
            "message_id": "m1",
            "text": "hello",
            "delivery": "after_turn",
            "checks": [],
        }


async def test_the_stream_reads_past_one_page(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(history, "_PAGE", 2)
    session_id = await harness.session(messages(4))

    async with open_stream(
        harness.app, f"/v1/sessions/{session_id}/stream", secret=harness.secret
    ) as stream:
        assert [f.id for f in await stream.frames(5)] == [1, 2, 3, 4, 5]
        await append(harness, session_id, "m5")
        await append(harness, session_id, "m6")
        await append(harness, session_id, "m7")
        assert [f.id for f in await stream.frames(3)] == [6, 7, 8]
        assert await stream.silent()


async def test_the_stream_forwards_deltas_without_an_id(harness: Harness) -> None:
    session_id = await harness.session()

    async with open_stream(
        harness.app, f"/v1/sessions/{session_id}/stream?after=1", secret=harness.secret
    ) as stream:
        await harness.bus.publish(session_id, Delta(kind="text", call_id="c1", text="Hel"))
        await harness.bus.publish(session_id, Delta(kind="status", call_id="c1", text="done"))
        text, status = await stream.frames(2)

        assert (text.event, text.id) == ("delta", None)
        assert text.data == {"type": "delta", "kind": "text", "call_id": "c1", "text": "Hel"}
        assert status.data == {"type": "delta", "kind": "status", "call_id": "c1", "text": "done"}


async def test_a_reader_that_joins_late_gets_the_output_in_flight_once(harness: Harness) -> None:
    session_id = await harness.session(messages(1))
    await harness.bus.publish(session_id, Delta(kind="reasoning", call_id="c1", text="Hm. "))
    await harness.bus.publish(session_id, Delta(kind="text", call_id="c1", text="Hel"))
    await harness.bus.publish(session_id, Delta(kind="text", call_id="c1", text="lo"))

    async with open_stream(
        harness.app, f"/v1/sessions/{session_id}/stream", secret=harness.secret
    ) as stream:
        replayed = await stream.frames(2)
        in_flight = await stream.frames(2)
        await harness.bus.publish(session_id, Delta(kind="text", call_id="c1", text=", world"))
        live = await stream.frame()

        assert [f.id for f in replayed] == [1, 2]
        assert [(f.event, f.id) for f in in_flight] == [("delta", None), ("delta", None)]
        assert {(f.data["kind"], f.data["text"]) for f in in_flight} == {
            ("reasoning", "Hm. "),
            ("text", "Hello"),
        }
        assert live.data["text"] == ", world"
        assert await stream.silent()


async def test_a_reader_that_joins_late_learns_that_the_model_call_waits_for_a_slot(
    harness: Harness,
) -> None:
    session_id = await harness.session(messages(1))
    waiting = Delta(kind="status", call_id="c1", text="queued", ahead=2)
    await harness.bus.publish(session_id, waiting)

    async with open_stream(
        harness.app, f"/v1/sessions/{session_id}/stream", secret=harness.secret
    ) as stream:
        replayed = await stream.frames(2)
        in_flight = await stream.frame()
        await harness.bus.publish(session_id, Delta(kind="status", call_id="c1", text="started"))
        live = await stream.frame()

        assert [f.id for f in replayed] == [1, 2]
        assert (in_flight.event, in_flight.id) == ("delta", None)
        assert in_flight.data == {
            "type": "delta",
            "kind": "status",
            "call_id": "c1",
            "text": "queued",
            "ahead": 2,
        }
        assert live.data == {"type": "delta", "kind": "status", "call_id": "c1", "text": "started"}
        assert await stream.silent()

    async with open_stream(
        harness.app, f"/v1/sessions/{session_id}/stream?after=2", secret=harness.secret
    ) as later:
        assert await later.silent()  # the call has its slot: there is nothing to say about it


async def test_output_of_a_call_the_replay_shows_finished_is_not_sent(harness: Harness) -> None:
    session_id = await harness.session()
    await harness.bus.publish(session_id, Delta(kind="text", call_id="c1", text="Hello"))
    await harness.store.append(session_id, [ModelCompleted(call_id="c1", text="Hello")])

    async with open_stream(
        harness.app, f"/v1/sessions/{session_id}/stream", secret=harness.secret
    ) as stream:
        assert [f.id for f in await stream.frames(2)] == [1, 2]
        assert await stream.silent()


async def test_reconnecting_with_last_event_id_neither_loses_nor_repeats(harness: Harness) -> None:
    session_id = await harness.session(messages(2))
    url = f"/v1/sessions/{session_id}/stream?after=0"
    seen: list[int | None] = []

    async with open_stream(harness.app, url, secret=harness.secret) as stream:
        seen += [f.id for f in await stream.frames(3)]
        await append(harness, session_id, "m3")
        seen.append((await stream.frame()).id)

    await append(harness, session_id, "m4")
    await append(harness, session_id, "m5")

    async with open_stream(
        harness.app, url, secret=harness.secret, headers={"Last-Event-ID": str(seen[-1])}
    ) as stream:
        seen += [f.id for f in await stream.frames(2)]
        await append(harness, session_id, "m6")
        seen.append((await stream.frame()).id)
        assert await stream.silent()

    assert seen == [1, 2, 3, 4, 5, 6, 7]


@pytest.mark.parametrize("moment", ["before_read", "after_read"])
async def test_an_event_appended_while_the_stream_replays_is_sent_once(moment: str) -> None:
    store = RacingStore()
    async with launch(store=store) as harness:
        session_id = await harness.session()

        async def a_writer_appends() -> None:
            await append(harness, session_id, "m1")

        setattr(store, moment, a_writer_appends)
        async with open_stream(
            harness.app, f"/v1/sessions/{session_id}/stream", secret=harness.secret
        ) as stream:
            assert [f.id for f in await stream.frames(2)] == [1, 2]
            assert await stream.silent()


async def test_a_stale_announcement_sends_nothing(harness: Harness) -> None:
    session_id = await harness.session(messages(1))

    async with open_stream(
        harness.app, f"/v1/sessions/{session_id}/stream", secret=harness.secret
    ) as stream:
        await stream.frames(2)
        await harness.bus.publish(session_id, Appended(seq=2))
        assert await stream.silent()


async def test_a_quiet_stream_sends_pings(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(stream_module, "PING_INTERVAL_S", 0.01)
    session_id = await harness.session()

    async with open_stream(
        harness.app, f"/v1/sessions/{session_id}/stream?after=1", secret=harness.secret
    ) as stream:
        first, second = await stream.frames(2)
        assert (first.event, first.comment) == (None, "ping")
        assert second.comment == "ping"

        seq = await append(harness, session_id, "m1")
        frames = [await stream.frame()]
        while frames[-1].comment == "ping":
            frames.append(await stream.frame())
        assert frames[-1].id == seq


async def test_a_revoked_key_ends_its_open_streams_at_the_next_keepalive(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(stream_module, "PING_INTERVAL_S", 0.01)
    session_id = await harness.session()
    key, secret = await harness.store.create_api_key(harness.tenant_id, label="laptop")
    url = f"/v1/sessions/{session_id}/stream?after=1"

    async with (
        open_stream(harness.app, url, secret=secret) as revoked,
        open_stream(harness.app, url, secret=harness.secret) as kept,
    ):
        assert (await revoked.frame()).comment == "ping"
        await harness.store.revoke_api_key(key.id)

        frame = await revoked.frame()
        while frame.comment == "ping":  # sent before the key was revoked, read only now
            frame = await revoked.frame()
        assert (frame.event, frame.id) == ("error", None)
        assert frame.data == {
            "error": {
                "kind": "unauthorized",
                "message": "send a valid API key as 'Authorization: Bearer <key>'",
            }
        }
        assert await revoked.ended()

        seq = await append(harness, session_id, "m1")
        frames = [await kept.frame()]
        while frames[-1].comment == "ping":
            frames.append(await kept.frame())
        assert frames[-1].id == seq

    async with open_stream(harness.app, url, secret=secret) as again:
        assert again.status == 401


async def test_a_revoked_key_ends_a_stream_too_busy_to_send_keepalives(harness: Harness) -> None:
    """Output that never pauses for a whole interval leaves no keepalive to ask at."""
    session_id = await harness.session()
    output = Delta(kind="text", call_id="c1", text="word ")
    revoked = asyncio.Event()
    now = 100.0

    async def still_allowed() -> bool:
        return not revoked.is_set()

    frames = stream_module.session_frames(
        harness.runtime,
        session_id,
        0,
        stop=asyncio.Event(),
        allowed=still_allowed,
        monotonic=lambda: now,
    )
    async with contextlib.aclosing(frames):
        assert (await anext(frames)).startswith(b"id: 1\n")
        await harness.bus.publish(session_id, output)
        assert (await anext(frames)).startswith(b"event: delta\n")

        revoked.set()
        now += stream_module.PING_INTERVAL_S - 1
        await harness.bus.publish(session_id, output)
        assert (await anext(frames)).startswith(b"event: delta\n")

        now += 1
        await harness.bus.publish(session_id, output)
        assert (await anext(frames)).startswith(b'event: error\ndata: {"error": {"kind": "unauth')
        with pytest.raises(StopAsyncIteration):
            await anext(frames)


async def test_a_disconnect_releases_the_stream(harness: Harness) -> None:
    session_id = await harness.session()
    assert await open_streams(harness) == "0.0"

    async with open_stream(
        harness.app, f"/v1/sessions/{session_id}/stream", secret=harness.secret
    ) as stream:
        await stream.frame()
        assert await open_streams(harness) == "1.0"

    assert await open_streams(harness) == "0.0"
    async with harness.bus.subscribe(session_id):
        pass  # the bus is still usable for the session after its reader left


async def test_streams_end_when_the_server_starts_to_shut_down(harness: Harness) -> None:
    session_id = await harness.session()

    async with open_stream(
        harness.app, f"/v1/sessions/{session_id}/stream", secret=harness.secret
    ) as stream:
        await stream.frame()
        state_of(harness.app).draining.set()
        assert await stream.ended()


async def test_the_stream_ends_when_the_bus_drops_the_reader(harness: Harness) -> None:
    session_id = await harness.session()

    async with open_stream(
        harness.app, f"/v1/sessions/{session_id}/stream", secret=harness.secret
    ) as stream:
        await stream.frame()
        await harness.bus.close()
        assert await stream.ended()


async def test_the_stream_ends_when_its_session_is_deleted(harness: Harness) -> None:
    session_id = await harness.session()

    async with open_stream(
        harness.app, f"/v1/sessions/{session_id}/stream", secret=harness.secret
    ) as stream:
        await stream.frame()
        await harness.client.delete(f"/v1/sessions/{session_id}")
        await harness.bus.publish(session_id, Appended(seq=2))
        assert await stream.ended()


@pytest.mark.parametrize("value", ["abc", "-1", "1.5", ""])
async def test_a_last_event_id_that_is_not_a_seq_is_refused(harness: Harness, value: str) -> None:
    session_id = await harness.session()

    response = await harness.client.get(
        f"/v1/sessions/{session_id}/stream", headers={"Last-Event-ID": value}
    )

    assert response.status_code == 422
    assert response.json()["error"]["kind"] == "invalid_request"


async def test_the_stream_needs_a_key_like_every_route(harness: Harness) -> None:
    session_id = await harness.session()

    async with open_stream(harness.app, f"/v1/sessions/{session_id}/stream", secret=None) as stream:
        assert stream.status == 401
        assert b"unauthorized" in await stream.body()
