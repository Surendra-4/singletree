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
from typing import get_origin

from pydantic import BaseModel, ValidationError

from singletree.config import ServerConfig
from singletree.protocols import SingletreeError

ENV_PREFIX = "SINGLETREE_"
CONFIG_PATH_ENV = "SINGLETREE_CONFIG"  # read by the CLI as the default for --config
_TEST_ENV_PREFIX = "SINGLETREE_TEST_"  # the test suite's own variables, never options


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
    problems = _range_problems(config)
    if problems:
        raise ConfigError("invalid configuration:\n" + "\n".join(f"  {p}" for p in problems))
    return config


def _read_file(path: Path) -> dict[str, object]:
    try:
        with path.open("rb") as file:
            return tomllib.load(file)
    except OSError as error:
        raise ConfigError(f"cannot read {path}: {error.strerror or error}") from error
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"{path} is not valid TOML: {error}") from error


def _is_override(name: str) -> bool:
    return (
        name.startswith(ENV_PREFIX)
        and name != CONFIG_PATH_ENV
        and not name.startswith(_TEST_ENV_PREFIX)
    )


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
            return get_origin(annotation) is tuple
        if not (isinstance(annotation, type) and issubclass(annotation, BaseModel)):
            raise ConfigError(f"{name}: {'.'.join(path[: depth + 1])} has no options of its own")
        model = annotation
    raise ConfigError(f"{name}: no option is named")


def _parse_list(name: str, raw: str) -> list[object]:
    if not raw.lstrip().startswith("["):
        return [item.strip() for item in raw.split(",") if item.strip()]
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as error:
        raise ConfigError(f"{name}: not a valid JSON array: {error}") from error
    if not isinstance(parsed, list):
        raise ConfigError(f"{name}: expected a JSON array")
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
    if "database_url" in loc or not isinstance(value, str | int | float | bool):
        return ""
    return f" (got {value!r})"


def _range_problems(config: ServerConfig) -> list[str]:
    positive = {
        "lease_s": config.lease_s,
        "worker_concurrency": config.worker_concurrency,
        "limits.max_active_sessions_per_tenant": config.limits.max_active_sessions_per_tenant,
        "limits.max_queue_per_endpoint": config.limits.max_queue_per_endpoint,
        "limits.requests_per_minute": config.limits.requests_per_minute,
        "limits.max_message_chars": config.limits.max_message_chars,
    }
    problems = [
        f"{option}: must be greater than 0 (got {value})"
        for option, value in positive.items()
        if value <= 0
    ]
    if not 0 < config.port < 65536:
        problems.append(f"port: must be between 1 and 65535 (got {config.port})")
    names = [endpoint.name for endpoint in config.endpoints]
    repeated = sorted({name for name in names if names.count(name) > 1})
    if repeated:
        problems.append(f"endpoints: more than one is named {', '.join(repeated)}")
    return problems
