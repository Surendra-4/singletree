from __future__ import annotations

import os
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from singletree.server import static

from .harness import Harness, launch


@pytest.fixture(autouse=True)
def no_built_ui(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Tests see a server without a bundled UI, whether or not one was built into this tree."""
    empty = tmp_path_factory.mktemp("no-ui")
    monkeypatch.setattr(static, "STATIC_DIR", empty)
    return empty


@pytest.fixture(autouse=True)
def no_settings_in_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Configuration comes from what a test sets, not from the machine it runs on."""
    for name in list(os.environ):
        if name.startswith("SINGLETREE_"):
            monkeypatch.delenv(name)


@pytest.fixture
async def harness() -> AsyncIterator[Harness]:
    async with launch() as running:
        yield running
