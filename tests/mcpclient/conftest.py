"""A process-driver sandbox for the calls, whose long outputs are saved to it."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from singletree.config import SandboxConfig
from singletree.protocols import Sandbox
from singletree.sandbox.process import ProcessSandboxProvider


@pytest.fixture
async def sandbox(tmp_path: Path) -> AsyncIterator[Sandbox]:
    provider = ProcessSandboxProvider(
        SandboxConfig(driver="unsafe-process", root=tmp_path / "workspaces")
    )
    yield await provider.get("ses_a", "tenant_1")
    await provider.close()
