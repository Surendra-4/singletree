"""The composition root: builds every part from a ServerConfig and wires them together."""

from __future__ import annotations

import contextlib
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import partial

from singletree.actions import DefaultStepRunner
from singletree.bus import open_bus
from singletree.config import ServerConfig
from singletree.engine import Engine
from singletree.ids import new_id
from singletree.mcpclient import McpManager
from singletree.metrics import Metrics
from singletree.model import open_models
from singletree.notes import newest_notes
from singletree.protocols import (
    Bus,
    EngineDeps,
    EventStore,
    InferenceScheduler,
    ModelRegistry,
    NoteSource,
    SandboxProvider,
    SessionDriver,
    ToolRegistry,
)
from singletree.sandbox import open_sandbox_provider
from singletree.scheduler import SlotScheduler
from singletree.store import open_store
from singletree.tools import builtin_registry
from singletree.tools.memory import add_memory_tools
from singletree.tools.web import add_web_tools
from singletree.web.fetch import WebClient


@dataclass(frozen=True, slots=True)
class Runtime:
    config: ServerConfig
    store: EventStore
    bus: Bus
    models: ModelRegistry
    scheduler: InferenceScheduler
    sandboxes: SandboxProvider
    tools: ToolRegistry
    engine: SessionDriver
    metrics: Metrics = field(default_factory=Metrics)
    mcp: McpManager = field(default_factory=lambda: McpManager(()))

    async def close(self) -> None:
        await self.mcp.close()
        await self.models.close()
        await self.sandboxes.close()
        await self.bus.close()
        await self.store.close()


async def build_runtime(config: ServerConfig) -> Runtime:
    """Open the store, bus, model clients, scheduler, sandboxes and tools, and build the engine.

    The sandbox self-test runs here, so a host that cannot isolate commands fails at startup.
    When a step fails, what the steps before it opened is closed again.
    """
    metrics = Metrics()
    async with contextlib.AsyncExitStack() as opened:
        store = await open_store(
            config.database_url,
            max_leased_per_tenant=config.limits.max_active_sessions_per_tenant,
            metrics=metrics,
        )
        opened.push_async_callback(store.close)
        await store.migrate()
        bus = await open_bus(config.database_url)
        opened.push_async_callback(bus.close)
        models = open_models(config.endpoints, metrics)
        opened.push_async_callback(models.close)
        scheduler = SlotScheduler(
            config.endpoints, models, max_queue=config.limits.max_queue_per_endpoint
        )
        sandboxes = open_sandbox_provider(config.sandbox)
        opened.push_async_callback(sandboxes.close)
        await sandboxes.selftest()
        tools = builtin_registry()
        add_web_tools(tools, WebClient(config.web))
        notes: NoteSource | None = None
        if config.memory.enabled:
            add_memory_tools(tools, store, config.memory)
            notes = partial(newest_notes, store, config.memory.max_shown_chars)
        mcp = McpManager(
            config.mcp, taken=lambda name: tools.get(name) is not None, metrics=metrics
        )
        opened.push_async_callback(mcp.close)
        await mcp.start()
        opened.pop_all()  # all open: from here on closing them is the Runtime's job
    deps = EngineDeps(
        store=store,
        bus=bus,
        models=models,
        scheduler=scheduler,
        sandboxes=sandboxes,
        tools=tools,
        steps=DefaultStepRunner(),
        new_id=new_id,
        now=lambda: datetime.now(UTC),
        monotonic=time.monotonic,
        metrics=metrics,
        notes=notes,
        source=mcp,
    )
    return Runtime(
        config=config,
        store=store,
        bus=bus,
        models=models,
        scheduler=scheduler,
        sandboxes=sandboxes,
        tools=tools,
        engine=Engine(deps),
        metrics=metrics,
        mcp=mcp,
    )
