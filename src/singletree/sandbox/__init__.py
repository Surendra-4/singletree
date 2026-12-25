"""Sandbox drivers: where a session's commands run and its files live.

`normalize` and `Refused` are the workspace path rule the guest enforces, for callers that must
spell a path the way the sandbox will.
"""

from __future__ import annotations

from singletree.config import SandboxConfig
from singletree.protocols import SandboxProvider
from singletree.sandbox.docker import DockerSandboxProvider
from singletree.sandbox.guest import Refused, normalize
from singletree.sandbox.process import ProcessSandboxProvider

__all__ = ["Refused", "normalize", "open_sandbox_provider"]


def open_sandbox_provider(config: SandboxConfig) -> SandboxProvider:
    """Build the configured driver. Nothing is checked until its `selftest` runs."""
    if config.driver == "docker":
        return DockerSandboxProvider(config)
    return ProcessSandboxProvider(config)
