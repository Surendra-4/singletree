"""The composition root: builds every part from a ServerConfig and wires them together."""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import UTC, datetime

from singletree.config import ServerConfig
from singletree.ids import new_id
from singletree.protocols import (
    Bus,
    EngineDeps,
    EventStore,
    InferenceScheduler,
    ModelRegistry,
    SandboxProvider,
    SessionDriver,
    ToolRegistry,
)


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

    async def close(self) -> None:
        await self.scheduler.close()
        await self.models.close()
        await self.sandboxes.close()
        await self.bus.close()
        await self.store.close()


async def build_runtime(config: ServerConfig) -> Runtime:
    """Open the store, bus, model clients, scheduler, sandboxes and tools, and build the engine.

    The sandbox self-test runs here, so a host that cannot isolate commands fails at startup.
    """
    from singletree.actions import DefaultStepRunner
    from singletree.bus import open_bus
    from singletree.engine import Engine
    from singletree.model import open_models
    from singletree.sandbox import open_sandbox_provider
    from singletree.scheduler import SlotScheduler
    from singletree.store import open_store
    from singletree.tools import builtin_registry

    store = await open_store(config.database_url)
    await store.migrate()
    bus = await open_bus(config.database_url)
    models = open_models(config.endpoints)
    scheduler = SlotScheduler(
        config.endpoints, models, max_queue=config.limits.max_queue_per_endpoint
    )
    sandboxes = open_sandbox_provider(config.sandbox)
    await sandboxes.selftest()
    tools = builtin_registry()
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
    )
