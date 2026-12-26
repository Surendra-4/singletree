"""Model clients: one per configured endpoint."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from singletree.config import EndpointConfig
from singletree.metrics import Metrics
from singletree.model.metered import MeteredClient
from singletree.model.openai_compat import OpenAICompatClient
from singletree.model.scripted import ScriptedClient
from singletree.protocols import ModelClient, ModelRegistry, NotFound

__all__ = ["Models", "OpenAICompatClient", "ScriptedClient", "open_models"]


class Models:
    """The ModelRegistry: fixed (endpoint, client) pairs by endpoint name."""

    def __init__(self, entries: Mapping[str, tuple[EndpointConfig, ModelClient]]) -> None:
        self._entries = dict(entries)

    def get(self, name: str) -> tuple[EndpointConfig, ModelClient]:
        try:
            return self._entries[name]
        except KeyError:
            raise NotFound(f"endpoint {name}") from None

    def names(self) -> list[str]:
        return list(self._entries)

    async def close(self) -> None:
        for _, client in self._entries.values():
            await client.close()


def open_models(
    endpoints: Sequence[EndpointConfig], metrics: Metrics | None = None
) -> ModelRegistry:
    """Build the client of every endpoint. Nothing is sent until a client is first used."""
    metrics = metrics or Metrics()
    entries: dict[str, tuple[EndpointConfig, ModelClient]] = {}
    for endpoint in endpoints:
        client: ModelClient = (
            ScriptedClient(endpoint)
            if endpoint.backend == "scripted"
            else OpenAICompatClient(endpoint)
        )
        entries[endpoint.name] = (endpoint, MeteredClient(client, endpoint.name, metrics))
    return Models(entries)
