"""The harnesses: one module each, named after the harness with `_` for `-`, that defines
`ADAPTER`, and its Dockerfile next to it. README.md says what an adapter provides."""

from __future__ import annotations

import importlib
from pathlib import Path

from ..core import Adapter

HERE = Path(__file__).resolve().parent


def names() -> list[str]:
    return sorted(path.stem.replace("_", "-") for path in HERE.glob("[a-z]*.py"))


def load(name: str) -> Adapter:
    if name not in names():
        raise ValueError(f"no such harness: {name} (there are {', '.join(names())})")
    module = importlib.import_module(f"{__name__}.{name.replace('-', '_')}")
    adapter = getattr(module, "ADAPTER", None)
    if not isinstance(adapter, Adapter) or adapter.name != name:
        raise ValueError(f"{module.__file__} does not define ADAPTER for {name}")
    return adapter
