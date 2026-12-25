"""Inference slot scheduling and the worker loop."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from typing import TYPE_CHECKING

from singletree.config import EndpointConfig
from singletree.protocols import ModelRegistry

if TYPE_CHECKING:
    from singletree.runtime import Runtime


class SlotScheduler:
    """Placeholder until the scheduler lands."""

    def __init__(
        self, endpoints: Sequence[EndpointConfig], models: ModelRegistry, *, max_queue: int
    ) -> None:
        raise NotImplementedError


class Worker:
    """Placeholder until the worker loop lands."""

    def __init__(self, runtime: Runtime, *, worker_id: str) -> None:
        raise NotImplementedError

    async def run(self, stop: asyncio.Event) -> None:
        raise NotImplementedError
