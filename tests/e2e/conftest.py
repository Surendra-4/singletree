from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path

import asyncpg
import pytest

from singletree.config import SandboxConfig, ServerConfig

from .stack import DEADLINE_S, Client, Server, ServerProcess, config_for, docker, serving


@pytest.fixture
async def server(tmp_path: Path) -> AsyncIterator[Server]:
    """The default stack: SQLite, no auth, scripted models, the unsafe-process sandbox."""
    async with serving(config_for(tmp_path)) as running:
        yield running


@pytest.fixture
async def client(server: Server) -> AsyncIterator[Client]:
    async with Client(server.url) as client:
        yield client


@pytest.fixture
async def start() -> AsyncIterator[Callable[[ServerConfig], Awaitable[ServerProcess]]]:
    """Starts `singletree serve` processes and kills whatever is left of them afterwards."""
    started: list[ServerProcess] = []

    async def start(config: ServerConfig) -> ServerProcess:
        process = ServerProcess(config)
        started.append(process)
        await process.start()
        return process

    yield start
    for process in started:
        await process.kill()


@pytest.fixture
async def containers(tmp_path: Path) -> AsyncIterator[SandboxConfig]:
    """The docker driver, or a skip on a host without Docker or without the image. Containers
    a test leaves are removed."""
    sandbox = SandboxConfig(driver="docker", root=tmp_path / "workspaces", memory_mb=256, pids=64)
    try:
        if not await docker("image", "inspect", "--format", "{{.Id}}", sandbox.image):
            pytest.skip(f"docker or the image {sandbox.image} is not available")
    except FileNotFoundError:
        pytest.skip("the docker command is not installed")
    yield sandbox
    left = await docker(
        "ps", "--all", "--quiet", "--filter", f"label=singletree.root={sandbox.root.resolve()}"
    )
    if left:
        await docker("rm", "--force", *left.split())


@pytest.fixture
async def postgres_url() -> AsyncIterator[str]:
    """A database URL that selects an empty schema of its own, dropped afterwards."""
    url = os.environ.get("TEST_SINGLETREE_POSTGRES_URL")
    if url is None:
        pytest.skip("TEST_SINGLETREE_POSTGRES_URL is not set")
    schema = f"e2e_{uuid.uuid4().hex}"
    admin = await asyncpg.connect(url, command_timeout=DEADLINE_S)
    try:
        await admin.execute(f"CREATE SCHEMA {schema}")
        try:
            yield f"{url}{'&' if '?' in url else '?'}search_path={schema}"
        finally:
            await admin.execute(f"DROP SCHEMA {schema} CASCADE")
    finally:
        await admin.close()
