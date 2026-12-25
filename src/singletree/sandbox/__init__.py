"""Sandbox drivers: where a session's commands run and its files live."""

from __future__ import annotations

from singletree.config import SandboxConfig
from singletree.protocols import SandboxProvider
from singletree.sandbox.docker import DockerSandboxProvider
from singletree.sandbox.process import ProcessSandboxProvider


def open_sandbox_provider(config: SandboxConfig) -> SandboxProvider:
    """Build the configured driver. Nothing is checked until its `selftest` runs."""
    if config.driver == "docker":
        return DockerSandboxProvider(config)
    return ProcessSandboxProvider(config)
