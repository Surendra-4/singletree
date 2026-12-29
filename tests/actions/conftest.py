"""The six built-in tools as the step runner sees them: their specs, without their code."""

from __future__ import annotations

import pytest

from singletree.events import SessionConfig
from singletree.protocols import ToolSpec
from singletree.tools import builtin_registry


@pytest.fixture
def tools() -> tuple[ToolSpec, ...]:
    return tuple(builtin_registry().specs(SessionConfig()))


@pytest.fixture
def read_file(tools: tuple[ToolSpec, ...]) -> ToolSpec:
    return tools[1]
