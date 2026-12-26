"""Counts and times the completions of a model client, whoever asks for them."""

from __future__ import annotations

import asyncio

from singletree.metrics import Metrics
from singletree.protocols import (
    Capabilities,
    DeltaSink,
    ModelClient,
    ModelError,
    ModelRequest,
    ModelResult,
)


class MeteredClient:
    def __init__(self, client: ModelClient, endpoint: str, metrics: Metrics) -> None:
        self.client = client
        self._endpoint = endpoint
        self._metrics = metrics
        for outcome in ("ok", "timeout"):  # an alert on an increase misses one that starts at 1
            metrics.model_calls.labels(endpoint, outcome)

    async def complete(
        self, request: ModelRequest, *, on_delta: DeltaSink | None = None
    ) -> ModelResult:
        outcome = "crashed"  # what is left when none of the below holds: a bug in the client
        try:
            result = await self.client.complete(request, on_delta=on_delta)
            outcome = "ok"
        except ModelError as error:
            outcome = error.kind
            raise
        except asyncio.CancelledError:
            outcome = "cancelled"
            raise
        finally:
            self._metrics.model_calls.labels(self._endpoint, outcome).inc()
        self._metrics.model_call_seconds.labels(self._endpoint).observe(result.total_ms / 1000)
        if result.ttft_ms is not None:
            first_token = self._metrics.model_first_token_seconds.labels(self._endpoint)
            first_token.observe(result.ttft_ms / 1000)
        tokens = self._metrics.model_tokens
        tokens.labels(self._endpoint, "in").inc(result.usage.prompt_tokens)
        tokens.labels(self._endpoint, "out").inc(result.usage.completion_tokens)
        return result

    async def capabilities(self) -> Capabilities:
        return await self.client.capabilities()

    async def check(self) -> None:
        await self.client.check()

    async def close(self) -> None:
        await self.client.close()
