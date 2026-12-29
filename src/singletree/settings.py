"""Loads the deployment configuration: a TOML file, then `SINGLETREE_*` environment overrides.

An override is named after the option it sets, upper-cased, with `__` between a section and
its option: `SINGLETREE_PORT`, `SINGLETREE_LIMITS__REQUESTS_PER_MINUTE`. A list option takes a
JSON array or comma-separated values. An empty variable is ignored.
"""

from __future__ import annotations

import json
import os
import tomllib
from collections.abc import Sequence
from pathlib import Path
from typing import get_args, get_origin

from pydantic import BaseModel, ValidationError

from singletree.config import EndpointConfig, ServerConfig
from singletree.protocols import SingletreeError

ENV_PREFIX = "SINGLETREE_"
CONFIG_PATH_ENV = "SINGLETREE_CONFIG"  # read by the CLI as the default for --config
_SINGLE_PROCESS_STORES = ("sqlite:", "memory:")  # database_url schemes one process must own


class ConfigError(SingletreeError):
    """The configuration file or an environment override is missing, malformed or invalid."""


def load_config(path: Path | None) -> ServerConfig:
    """Return the validated configuration, or raise ConfigError naming every bad option."""
    data = _read_file(path) if path is not None else {}
    for name, raw in sorted(os.environ.items()):
        if _is_override(name) and raw != "":
            _apply_override(data, name, raw)
    try:
        config = ServerConfig.model_validate(data)
    except ValidationError as error:
        raise ConfigError(_describe(error)) from error
    problems = _between_options(config)
    if problems:
        raise ConfigError("invalid configuration:\n" + "\n".join(f"  {p}" for p in problems))
    return config


def _between_options(config: ServerConfig) -> list[str]:
    """What is wrong with options that are each valid alone: the rules the models cannot
    state field by field."""
    problems = []
    # A session names its endpoint.
    names = [endpoint.name for endpoint in config.endpoints]
    repeated = sorted({name for name in names if names.count(name) > 1})
    if repeated:
        problems.append(f"endpoints: more than one is named {', '.join(repeated)}")
    problems += _fallback_problems(config.endpoints)
    servers = [server.name for server in config.mcp]
    twice = sorted({name for name in servers if servers.count(name) > 1})
    if twice:
        problems.append(f"mcp: more than one server is named {', '.join(twice)}")
    if config.auth == "oidc":
        problems += [
            f'oidc.{name}: required with auth = "oidc"'
            for name in ("issuer", "client_id", "public_url")
            if not getattr(config.oidc, name)
        ]
    # Half a server needs its other half in another process, on a store both can open.
    if config.role != "all" and config.database_url.startswith(_SINGLE_PROCESS_STORES):
        problems.append(
            f'role: "{config.role}" runs half of the server, and the other half would be '
            "another process, which a SQLite or memory database_url cannot serve; use role "
            '"all", or a postgresql:// database_url'
        )
    return problems


def _fallback_problems(endpoints: Sequence[EndpointConfig]) -> list[str]:
    """A fallback has to exist, and following fallbacks has to come to an end."""
    fallbacks = {endpoint.name: endpoint.fallback for endpoint in endpoints}
    problems = [
        f"endpoints: the fallback of {name} is {fallback}, and no endpoint has that name"
        for name, fallback in fallbacks.items()
        if fallback is not None and fallback not in fallbacks
    ]
    for name in fallbacks:
        chain = [name]
        while (following := fallbacks.get(chain[-1])) is not None and following not in chain:
            chain.append(following)
        if following == name == min(chain):  # each circle is reported once
            circle = " -> ".join([*chain, name])
            problems.append(f"endpoints: the fallbacks go in a circle: {circle}")
    return problems


def _read_file(path: Path) -> dict[str, object]:
    try:
        with path.open("rb") as file:
            return tomllib.load(file)
    except OSError as error:
        raise ConfigError(f"cannot read {path}: {error.strerror or error}") from error
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"{path} is not valid TOML: {error}") from error


def _is_override(name: str) -> bool:
    return name.startswith(ENV_PREFIX) and name != CONFIG_PATH_ENV


def _apply_override(data: dict[str, object], name: str, raw: str) -> None:
    path = name.removeprefix(ENV_PREFIX).lower().split("__")
    value = _parse_list(name, raw) if _is_list_option(name, path) else raw
    node = data
    for section in path[:-1]:
        child = node.setdefault(section, {})
        if not isinstance(child, dict):
            raise ConfigError(f"{name}: {section} is not a section in the configuration file")
        node = child
    node[path[-1]] = value


def _is_list_option(name: str, path: Sequence[str]) -> bool:
    model: type[BaseModel] = ServerConfig
    for depth, part in enumerate(path):
        field = model.model_fields.get(part)
        if field is None:
            raise ConfigError(f"{name}: there is no option {'.'.join(path)}")
        annotation = field.annotation
        if depth == len(path) - 1:
            break
        if not (isinstance(annotation, type) and issubclass(annotation, BaseModel)):
            raise ConfigError(f"{name}: {'.'.join(path[: depth + 1])} has no options of its own")
        model = annotation
    # A list option that may also be left unset is annotated as a tuple or None.
    return any(get_origin(kind) is tuple for kind in (annotation, *get_args(annotation)))


def _parse_list(name: str, raw: str) -> list[object]:
    if not raw.lstrip().startswith("["):
        return [item.strip() for item in raw.split(",") if item.strip()]
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as error:
        raise ConfigError(f"{name}: not a valid JSON array: {error}") from error
    assert isinstance(parsed, list)  # text that starts with "[" parses as a list or not at all
    return parsed


def _describe(error: ValidationError) -> str:
    lines = []
    for item in error.errors():
        option = ".".join(str(part) for part in item["loc"])
        if item["type"] == "extra_forbidden":
            lines.append(f"  {option}: there is no such option")
        elif item["type"] == "missing":
            lines.append(f"  {option}: required")
        else:
            lines.append(f"  {option}: {item['msg']}{_shown_input(item['loc'], item['input'])}")
    return "invalid configuration:\n" + "\n".join(lines)


def _shown_input(loc: Sequence[int | str], value: object) -> str:
    """The offending value, unless it could hold a credential or is too big to help."""
    secret = "database_url" in loc or "search_url" in loc  # both can be written with a password
    if secret or not isinstance(value, str | int | float | bool):
        return ""
    return f" (got {value!r})"
