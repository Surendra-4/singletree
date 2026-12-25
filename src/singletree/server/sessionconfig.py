"""Turns the partial config a client sends into a complete, checked SessionConfig."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from pathlib import Path

from pydantic import JsonValue, ValidationError

from singletree.bench.profiles import Profile, ProfileError, apply_profile, load_profile
from singletree.events import SessionConfig
from singletree.protocols import ModelRegistry, NotFound
from singletree.runtime import Runtime
from singletree.server.errors import describe_validation, invalid

logger = logging.getLogger(__name__)


def default_config(models: ModelRegistry) -> SessionConfig:
    """SessionConfig's defaults, pointed at the first configured model when none is called
    `default`, so a session created with no config can always run."""
    config = SessionConfig()
    names = models.names()
    if not names or config.model in names:
        return config
    return config.model_copy(update={"model": names[0]})


async def complete_config(runtime: Runtime, partial: Mapping[str, JsonValue]) -> SessionConfig:
    """The session's config: what the client set, then the feature profile the bench measured
    for the model, then the defaults. Refuses a model or tool this server does not have."""
    try:
        config = SessionConfig.model_validate(partial)
    except ValidationError as error:
        raise invalid(describe_validation(error, prefix="config")) from error
    if "model" not in config.model_fields_set:
        config = config.model_copy(update={"model": default_config(runtime.models).model})
    try:
        endpoint, _ = runtime.models.get(config.model)
    except NotFound:
        known = ", ".join(runtime.models.names()) or "none"
        raise invalid(
            f"config.model: no model is named {config.model!r}; configured models: {known}"
        ) from None
    unknown = [name for name in config.tools or () if runtime.tools.get(name) is None]
    if unknown:
        raise invalid(f"config.tools: no tool is named {', '.join(unknown)}")
    profile = await _profile(runtime.config.profiles_dir, endpoint.model)
    return config if profile is None else apply_profile(config, profile)


async def _profile(directory: Path | None, model: str) -> Profile | None:
    """The model's profile, when the deployment keeps profiles and has one for it.

    A profile that cannot be used is logged and left out: a bad file on disk must not stop
    sessions from being created.
    """
    if directory is None:
        return None
    try:
        return await asyncio.to_thread(load_profile, directory, model)
    except (ProfileError, OSError, ValueError):  # ValueError: not UTF-8, or no usable file name
        logger.warning(
            "profile ignored", extra={"model": model, "directory": str(directory)}, exc_info=True
        )
        return None
