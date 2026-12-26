"""A container that outlives its server goes on seeing the directory it was started on."""

from __future__ import annotations

import asyncio
import shutil
import subprocess
from pathlib import Path

import pytest

from singletree.backup import restore_backup, write_backup
from singletree.config import SandboxConfig
from singletree.events import SessionConfig
from singletree.sandbox.docker import DockerSandboxProvider
from singletree.store import open_store

from .conftest import Deployment

pytestmark = pytest.mark.docker


def docker(*arguments: str) -> str:
    done = subprocess.run(["docker", *arguments], capture_output=True, text=True, check=False)
    return done.stdout.strip()


def test_after_a_restore_a_container_left_running_works_in_the_restored_directory(
    sqlite: Deployment, tmp_path: Path
) -> None:
    sandbox = SandboxConfig(driver="docker", root=sqlite.root, memory_mb=256, pids=64)
    if shutil.which("docker") is None or not docker("image", "inspect", sandbox.image):
        pytest.skip(f"docker or the image {sandbox.image} is not available")
    config = sqlite.config.model_copy(update={"sandbox": sandbox})

    async def session_with_a_running_container() -> str:
        store = await open_store(config.database_url)
        try:
            await store.migrate()
            tenant = await store.create_tenant("acme")
            session = await store.create_session(tenant.id, SessionConfig())
        finally:
            await store.close()
        box = await DockerSandboxProvider(sandbox).get(session.id, "ten_1")
        await box.exec("echo kept > kept.txt", timeout_s=30)
        return session.id  # the provider is never closed: its server has crashed

    async def go_on(session_id: str) -> str:
        provider = DockerSandboxProvider(sandbox)
        try:
            box = await provider.get(session_id, "ten_1")
            return (await box.exec("cat kept.txt; echo new > new.txt", timeout_s=30)).stdout
        finally:
            await provider.close()

    try:
        session_id = asyncio.run(session_with_a_running_container())
        is_running = ("inspect", "--format", "{{.State.Running}}", f"st-{session_id}")
        write_backup(config, tmp_path / "backup")
        assert docker(*is_running) == "true"
        sqlite.wipe()

        restore_backup(config, tmp_path / "backup")

        assert docker(*is_running) == "false"
        assert asyncio.run(go_on(session_id)) == "kept\n"
        assert (sqlite.root / session_id / "new.txt").read_text() == "new\n"
    finally:
        label = f"label=singletree.root={sandbox.root.resolve()}"
        left = docker("ps", "--all", "--quiet", "--filter", label)
        if left:
            docker("rm", "--force", *left.split())
