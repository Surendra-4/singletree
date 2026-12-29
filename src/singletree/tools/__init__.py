"""Built-in tools: the six every session is given, then those a session asks for."""

from __future__ import annotations

from singletree.tools.base import BuiltinRegistry
from singletree.tools.delegate import DELEGATE
from singletree.tools.files import EDIT_FILE, LIST_FILES, READ_FILE, WRITE_FILE
from singletree.tools.search import SEARCH
from singletree.tools.shell import RUN


def builtin_registry() -> BuiltinRegistry:
    """The built-in tools. The order is fixed: it is part of every prompt and its cache key."""
    registry = BuiltinRegistry([LIST_FILES, READ_FILE, SEARCH, WRITE_FILE, EDIT_FILE, RUN])
    registry.add([DELEGATE], lambda config: config.features.subagents)
    return registry
