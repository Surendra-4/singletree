"""Sandbox drivers."""

from __future__ import annotations

from singletree.config import SandboxConfig
from singletree.protocols import SandboxProvider


def open_sandbox_provider(config: SandboxConfig) -> SandboxProvider:
    """Placeholder until the sandbox drivers land."""
    raise NotImplementedError
