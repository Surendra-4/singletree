"""A running app over the memory store and bus, with fakes for everything below the server."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass

import httpx
from fastapi import FastAPI

from singletree.bus.memory import MemoryBus
from singletree.config import EndpointConfig, Limits, ServerConfig
from singletree.events import Event, EventData, SessionConfig
from singletree.mcpclient import McpManager
from singletree.protocols import Capabilities, ModelClient
from singletree.runtime import Runtime
from singletree.server import create_app
from singletree.store.memory import MemoryStore
from singletree.testing import NullModelClient, StaticModels

from .fakes import CountingScheduler, FakeSandboxes, FakeTools, NeverDriver


class RacingStore(MemoryStore):
    """A store where a test can slip a write in just before or just after the next read, the
    way a concurrent writer would."""

    def __init__(self) -> None:
        super().__init__()
        self.before_read: Callable[[], Awaitable[None]] | None = None
        self.after_read: Callable[[], Awaitable[None]] | None = None

    async def read(
        self, session_id: str, *, after_seq: int = 0, limit: int | None = None
    ) -> list[Event]:
        before, after = self.before_read, self.after_read
        self.before_read = self.after_read = None
        if before is not None:
            await before()
        events = list(await super().read(session_id, after_seq=after_seq, limit=limit))
        if after is not None:
            await after()
        return events


class CountingStore(MemoryStore):
    """A store that counts the events it was asked to read."""

    def __init__(self) -> None:
        super().__init__()
        self.events_read = 0

    async def read(
        self, session_id: str, *, after_seq: int = 0, limit: int | None = None
    ) -> list[Event]:
        events = await super().read(session_id, after_seq=after_seq, limit=limit)
        self.events_read += len(events)
        return events


def client_for(
    app: FastAPI, secret: str | None, *, base_url: str = "http://test"
) -> httpx.AsyncClient:
    headers = {"Authorization": f"Bearer {secret}"} if secret else {}
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=base_url, headers=headers
    )


def local_client(app: FastAPI) -> httpx.AsyncClient:
    """A client without a key that reaches the server the way a browser on its machine does."""
    return client_for(app, None, base_url="http://127.0.0.1:8642")


@dataclass
class Harness:
    app: FastAPI
    runtime: Runtime
    store: MemoryStore
    bus: MemoryBus
    sandboxes: FakeSandboxes
    client: httpx.AsyncClient  # authenticated as the first tenant
    tenant_id: str
    secret: str

    async def other_tenant(self) -> httpx.AsyncClient:
        """A client that holds a valid key of a second tenant."""
        tenant = await self.store.create_tenant("other")
        _, secret = await self.store.create_api_key(tenant.id)
        return client_for(self.app, secret)

    async def session(self, events: Sequence[EventData] = ()) -> str:
        """A session of the first tenant whose log continues with `events`."""
        record = await self.store.create_session(self.tenant_id, SessionConfig(), events=events)
        return record.id

    async def log(self, session_id: str) -> list[EventData]:
        return [event.data for event in await self.store.read(session_id)]

    async def a_worker_was_woken(self) -> bool:
        """Whether `notify_work` was called since this was last asked."""
        try:
            await asyncio.wait_for(self.bus.wait_work(5), 0.02)
        except TimeoutError:
            return False
        return True


def models(clients: dict[str, ModelClient] | None = None) -> StaticModels:
    clients = clients or {"default": NullModelClient(Capabilities(context_window=4096, slots=2))}
    return StaticModels(
        {
            name: (EndpointConfig(name=name, base_url="http://unused", model=f"{name}-id"), client)
            for name, client in clients.items()
        }
    )


def api_config(**changes: object) -> ServerConfig:
    """An API-only configuration with a request budget no test exhausts by accident."""
    base = ServerConfig(role="api", limits=Limits(requests_per_minute=10_000))
    return base.model_copy(update=changes)


def make_runtime(
    config: ServerConfig | None = None,
    store: MemoryStore | None = None,
    registry: StaticModels | None = None,
    mcp: McpManager | None = None,
) -> Runtime:
    return Runtime(
        config=config or api_config(),
        store=store or MemoryStore(),
        bus=MemoryBus(),
        models=registry or models(),
        scheduler=CountingScheduler(),
        sandboxes=FakeSandboxes(),
        tools=FakeTools(),
        engine=NeverDriver(),
        mcp=mcp or McpManager(()),
    )


@contextlib.asynccontextmanager
async def launch(
    *,
    config: ServerConfig | None = None,
    store: MemoryStore | None = None,
    registry: StaticModels | None = None,
    mcp: McpManager | None = None,
    idp_transport: httpx.AsyncBaseTransport | None = None,
) -> AsyncIterator[Harness]:
    """Start an app with one tenant and its key, and shut it down afterwards."""
    runtime = make_runtime(config, store, registry, mcp)
    assert isinstance(runtime.store, MemoryStore)
    assert isinstance(runtime.bus, MemoryBus)
    assert isinstance(runtime.sandboxes, FakeSandboxes)
    tenant = await runtime.store.create_tenant("first")
    _, secret = await runtime.store.create_api_key(tenant.id)
    app = create_app(runtime, idp_transport=idp_transport)
    async with app.router.lifespan_context(app):
        yield Harness(
            app=app,
            runtime=runtime,
            store=runtime.store,
            bus=runtime.bus,
            sandboxes=runtime.sandboxes,
            client=client_for(app, secret),
            tenant_id=tenant.id,
            secret=secret,
        )
