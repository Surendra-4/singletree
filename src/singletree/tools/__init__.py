"""Built-in tools: the six the model is given, in the order the prompt shows them."""

from __future__ import annotations

from singletree.protocols import ToolRegistry
from singletree.tools.base import BuiltinRegistry
from singletree.tools.files import EDIT_FILE, LIST_FILES, READ_FILE, WRITE_FILE
from singletree.tools.search import SEARCH
from singletree.tools.shell import RUN


def builtin_registry() -> ToolRegistry:
    """The built-in tools. The order is fixed: it is part of every prompt and its cache key."""
    return BuiltinRegistry([LIST_FILES, READ_FILE, SEARCH, WRITE_FILE, EDIT_FILE, RUN])
