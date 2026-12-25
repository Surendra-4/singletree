"""Model clients."""

from __future__ import annotations

from collections.abc import Sequence

from singletree.config import EndpointConfig
from singletree.protocols import ModelRegistry


def open_models(endpoints: Sequence[EndpointConfig]) -> ModelRegistry:
    """Placeholder until the model layer lands."""
    raise NotImplementedError
