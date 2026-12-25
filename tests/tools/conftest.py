"""Fixtures for the tool tests: the built-in tools on a process-driver sandbox."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from singletree.config import SandboxConfig
from singletree.events import Budgets
from singletree.protocols import Sandbox, ToolContext
from singletree.sandbox.process import ProcessSandboxProvider


@pytest.fixture
async def sandbox(tmp_path: Path) -> AsyncIterator[Sandbox]:
    provider = ProcessSandboxProvider(
        SandboxConfig(driver="unsafe-process", root=tmp_path / "workspaces")
    )
    yield await provider.get("ses_1", "tenant_1")
    await provider.close()


@pytest.fixture
def workspace(tmp_path: Path, sandbox: Sandbox) -> Path:
    """The directory behind the `sandbox` fixture."""
    return tmp_path / "workspaces" / "ses_1"


@pytest.fixture
def ctx(sandbox: Sandbox) -> ToolContext:
    return ToolContext(
        session_id="ses_1",
        tenant_id="tenant_1",
        call_id="call_1",
        sandbox=sandbox,
        budgets=Budgets(),
    )
