"""A store with no free connection in time: requests are turned away with 503 and a time to
come back, and an open stream ends between frames. Nothing surfaces as a 500."""

from __future__ import annotations

import httpx
import pytest

from singletree.events import Appended, Event, EventData, UserMessage
from singletree.protocols import ApiKey, Overloaded, SessionRecord
from singletree.store.memory import MemoryStore

from .harness import Harness, launch
from .sse import open_stream
from .test_auth import OTHER_ROUTES, SESSION_ROUTES

RETRY_S = 4.2  # answered as whole seconds, rounded up


class BusyStore(MemoryStore):
    """A store whose named operations find every connection of the pool taken."""

    def __init__(self) -> None:
        super().__init__()
        self.busy: set[str] = set()

    def _take_connection(self, operation: str) -> None:
        if operation in self.busy:
            raise Overloaded(RETRY_S)

    async def resolve_api_key(self, secret: str) -> ApiKey | None:
        self._take_connection("resolve_api_key")
        return await super().resolve_api_key(secret)

    async def get_session(
        self, session_id: str, *, tenant_id: str | None = None
    ) -> SessionRecord | None:
        self._take_connection("get_session")
        return await super().get_session(session_id, tenant_id=tenant_id)

    async def read(
        self, session_id: str, *, after_seq: int = 0, limit: int | None = None
    ) -> list[Event]:
        self._take_connection("read")
        return list(await super().read(session_id, after_seq=after_seq, limit=limit))


def is_turned_away(response: httpx.Response) -> bool:
    return (
        response.status_code == 503
        and response.json()["error"]["kind"] == "overloaded"
        and response.headers["retry-after"] == "5"
    )


@pytest.mark.parametrize("operation", ["resolve_api_key", "get_session"])
@pytest.mark.parametrize(("method", "path", "body"), SESSION_ROUTES)
async def test_every_session_route_turns_callers_away_while_the_store_is_overloaded(
    operation: str, method: str, path: str, body: dict[str, object] | None
) -> None:
    store = BusyStore()
    async with launch(store=store) as harness:
        session_id = await harness.session()
        store.busy = {operation}

        response = await harness.client.request(
            method, f"/v1/sessions/{session_id}{path}", json=body
        )

        assert is_turned_away(response)


@pytest.mark.parametrize(("method", "path"), OTHER_ROUTES)
async def test_every_other_route_turns_callers_away_too(method: str, path: str) -> None:
    store = BusyStore()
    async with launch(store=store) as harness:
        store.busy = {"resolve_api_key"}

        assert is_turned_away(await harness.client.request(method, path))


async def append(harness: Harness, session_id: str, data: EventData) -> None:
    stored = await harness.store.append(session_id, [data])
    await harness.bus.publish(session_id, Appended(seq=stored[-1].seq))


async def test_an_open_stream_ends_between_frames_and_resumes_without_loss() -> None:
    store = BusyStore()
    async with launch(store=store) as harness:
        session_id = await harness.session()
        url = f"/v1/sessions/{session_id}/stream"

        async with open_stream(harness.app, url, secret=harness.secret) as stream:
            assert (await stream.frame()).id == 1
            store.busy = {"read"}
            await append(harness, session_id, UserMessage(message_id="m1", text="first"))

            # What is left of the response: how long to stay away, and then its end.
            assert await stream.body() == b"retry: 4200\n\n"

        await append(harness, session_id, UserMessage(message_id="m2", text="second"))
        store.busy = set()
        async with open_stream(
            harness.app, url, secret=harness.secret, headers={"Last-Event-ID": "1"}
        ) as stream:
            assert [frame.id for frame in await stream.frames(2)] == [2, 3]
            assert await stream.silent()


async def test_a_stream_that_cannot_even_replay_the_log_ends_the_same_way() -> None:
    store = BusyStore()
    async with launch(store=store) as harness:
        session_id = await harness.session()
        store.busy = {"read"}

        async with open_stream(
            harness.app, f"/v1/sessions/{session_id}/stream", secret=harness.secret
        ) as stream:
            assert stream.status == 200
            assert await stream.body() == b"retry: 4200\n\n"
