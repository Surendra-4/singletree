"""Turns the partial config a client sends into a complete, checked SessionConfig."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from pathlib import Path

from pydantic import JsonValue, ValidationError

from singletree.bench.profiles import Profile, ProfileError, apply_profile, load_profile
from singletree.config import Limits
from singletree.events import SessionConfig
from singletree.protocols import ModelRegistry, NotFound
from singletree.runtime import Runtime
from singletree.server.bounds import bounded_budgets
from singletree.server.errors import describe_validation, invalid

logger = logging.getLogger(__name__)


def default_config(models: ModelRegistry, limits: Limits) -> SessionConfig:
    """SessionConfig's defaults, pointed at the first configured model when none is called
    `default`, and with budgets no larger than the deployment allows, so a session created
    with no config can always run."""
    config = _within(SessionConfig(), limits)
    names = models.names()
    if not names or config.model in names:
        return config
    return config.model_copy(update={"model": names[0]})


async def complete_config(runtime: Runtime, partial: Mapping[str, JsonValue]) -> SessionConfig:
    """The session's config: what the client set, then the feature profile the bench measured
    for the model, then the defaults. Refuses a model or tool this server does not have, a
    feature it does not offer, and a budget over the deployment's bound for it."""
    limits = runtime.config.limits
    try:
        config = SessionConfig.model_validate(partial)
    except ValidationError as error:
        raise invalid(describe_validation(error, prefix="config")) from error
    config = _within(config, limits)
    if "model" not in config.model_fields_set:
        config = config.model_copy(update={"model": default_config(runtime.models, limits).model})
    try:
        endpoint, _ = runtime.models.get(config.model)
    except NotFound:
        known = ", ".join(runtime.models.names()) or "none"
        raise invalid(
            f"config.model: no model is named {config.model!r}; configured models: {known}"
        ) from None
    web = runtime.config.web
    if config.features.web and not web.fetch and web.search_url is None:
        raise invalid(
            "config.features.web: this server has no web tools; its operator turns them on with "
            "web.fetch or web.search_url"
        )
    servers = runtime.mcp.names()
    missing = [name for name in config.features.mcp if name not in servers]
    if missing:
        raise invalid(
            f"config.features.mcp: no MCP server is named {', '.join(map(repr, missing))}; "
            f"configured servers: {', '.join(servers) or 'none'}"
        )
    if config.features.memory and not runtime.config.memory.enabled:
        raise invalid("config.features.memory: memory is off on this server")
    # The switches come first: a tool that is missing because its feature is off is not an
    # unknown name. A tool of a session's MCP server is named after the server, which may be away
    # just now.
    prefixes = tuple(f"{name}_" for name in config.features.mcp)
    unknown = [
        name
        for name in config.tools or ()
        if runtime.tools.get(name) is None and not name.startswith(prefixes)
    ]
    if unknown:
        raise invalid(f"config.tools: no tool is named {', '.join(unknown)}")
    profile = await _profile(runtime.config.profiles_dir, endpoint.model)
    return config if profile is None else apply_profile(config, profile)


def _within(config: SessionConfig, limits: Limits) -> SessionConfig:
    budgets = bounded_budgets(config.budgets, limits)
    return config if budgets is config.budgets else config.model_copy(update={"budgets": budgets})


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
