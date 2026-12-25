"""Turns the partial config a client sends into a complete, checked SessionConfig."""

from __future__ import annotations

from collections.abc import Mapping

from pydantic import JsonValue, ValidationError

from singletree.events import SessionConfig
from singletree.protocols import ModelRegistry, NotFound
from singletree.runtime import Runtime
from singletree.server.errors import describe_validation, invalid


def default_config(models: ModelRegistry) -> SessionConfig:
    """SessionConfig's defaults, pointed at the first configured model when none is called
    `default`, so a session created with no config can always run."""
    config = SessionConfig()
    names = models.names()
    if not names or config.model in names:
        return config
    return config.model_copy(update={"model": names[0]})


def complete_config(runtime: Runtime, partial: Mapping[str, JsonValue]) -> SessionConfig:
    """Lay `partial` over the defaults and refuse a model or tool this server does not have."""
    merged = _overlay(default_config(runtime.models).model_dump(mode="json"), partial)
    try:
        config = SessionConfig.model_validate(merged)
    except ValidationError as error:
        raise invalid(describe_validation(error, prefix="config")) from error
    try:
        runtime.models.get(config.model)
    except NotFound:
        known = ", ".join(runtime.models.names()) or "none"
        raise invalid(
            f"config.model: no model is named {config.model!r}; configured models: {known}"
        ) from None
    unknown = [name for name in config.tools or () if runtime.tools.get(name) is None]
    if unknown:
        raise invalid(f"config.tools: no tool is named {', '.join(unknown)}")
    return config


def _overlay(base: dict[str, JsonValue], patch: Mapping[str, JsonValue]) -> dict[str, JsonValue]:
    merged = dict(base)
    for key, value in patch.items():
        current = merged.get(key)
        if isinstance(current, dict) and isinstance(value, dict):
            merged[key] = _overlay(current, value)
        else:
            merged[key] = value
    return merged
