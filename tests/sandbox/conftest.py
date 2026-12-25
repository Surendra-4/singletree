"""Fixtures for the sandbox tests: a process-driver sandbox, and Docker ones on hosts that can."""

from __future__ import annotations

import shutil
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from sandbox_support import FakeClock, docker, remove_containers

from singletree.config import SandboxConfig
from singletree.protocols import Sandbox
from singletree.sandbox.docker import DockerSandboxProvider
from singletree.sandbox.process import ProcessSandboxProvider

IMAGE = "singletree-sandbox:latest"


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return tmp_path / "workspaces"


@pytest.fixture
async def provider(root: Path) -> AsyncIterator[ProcessSandboxProvider]:
    provider = ProcessSandboxProvider(SandboxConfig(driver="unsafe-process", root=root))
    yield provider
    await provider.close()


@pytest.fixture
async def sandbox(provider: ProcessSandboxProvider) -> Sandbox:
    return await provider.get("ses_1", "tenant_1")


@pytest.fixture
def workspace(root: Path) -> Path:
    """The directory behind the `sandbox` fixture."""
    return root / "ses_1"


@pytest.fixture(scope="session")
def docker_image() -> str:
    """The sandbox image, or a skip on a host without Docker or without the image built."""
    if shutil.which("docker") is None:
        pytest.skip("the docker command is not installed")
    if not docker("image", "inspect", "--format", "{{.Id}}", IMAGE):
        pytest.skip(f"{IMAGE} is not built: see deploy/sandbox.Dockerfile")
    return IMAGE


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def docker_config(docker_image: str, root: Path) -> SandboxConfig:
    return SandboxConfig(
        driver="docker", root=root, image=docker_image, memory_mb=256, pids=64, idle_stop_s=600
    )


@pytest.fixture
async def docker_provider(
    docker_config: SandboxConfig, clock: FakeClock
) -> AsyncIterator[DockerSandboxProvider]:
    provider = DockerSandboxProvider(docker_config, clock=clock)
    yield provider
    await provider.close()
    remove_containers(docker_config.root)
