"""The `docker` driver against a real daemon: confinement, lifecycle, and failing closed."""

from __future__ import annotations

import asyncio
import os
import secrets
from pathlib import Path

import pytest
from sandbox_support import FakeClock, docker, eventually, remove_containers

from singletree.config import SandboxConfig
from singletree.protocols import (
    DirEntry,
    Sandbox,
    SandboxBusy,
    SandboxError,
    SandboxUnavailable,
)
from singletree.sandbox import docker as docker_driver
from singletree.sandbox.docker import DockerSandbox, DockerSandboxProvider

pytestmark = pytest.mark.docker

PROCESSES = "for p in /proc/[0-9]*; do tr '\\0' ' ' < $p/cmdline; echo; done"


@pytest.fixture
def session_id() -> str:
    """Unique per test, because container names are global on the host."""
    return f"t{secrets.token_hex(6)}"


@pytest.fixture
async def box(docker_provider: DockerSandboxProvider, session_id: str) -> Sandbox:
    return await docker_provider.get(session_id, "tenant_1")


def running(session_id: str) -> bool:
    return docker("inspect", "--format", "{{.State.Running}}", f"st-{session_id}") == "true"


# ---------------------------------------------------------------------------- confinement


async def test_commands_run_at_the_workspace_root_with_streams_and_no_input(box: Sandbox) -> None:
    result = await box.exec("cat; pwd; echo err >&2; exit 4", timeout_s=30)

    assert (result.stdout, result.stderr, result.exit_code) == ("/workspace\n", "err\n", 4)


async def test_running_python_leaves_no_cache_in_the_workspace(box: Sandbox) -> None:
    """A cache would be recorded by every snapshot and shown as a changed file."""
    result = await box.exec(
        "echo 'X = 1' > mod.py; python3 -c 'import mod; print(mod.X)'; echo $PYTEST_ADDOPTS; ls -A",
        timeout_s=30,
    )

    assert result.stdout.splitlines()[:2] == ["1", "-p no:cacheprovider"]
    assert "__pycache__" not in result.stdout


async def test_commands_run_as_the_harness_user_without_privileges(
    box: Sandbox, root: Path, session_id: str
) -> None:
    result = await box.exec(
        "id -u; grep -E '^(CapEff|NoNewPrivs)' /proc/self/status; echo made > made.txt",
        timeout_s=30,
    )

    assert os.getuid() != 0
    assert result.stdout.split() == [
        str(os.getuid()),
        "CapEff:",
        "0000000000000000",
        "NoNewPrivs:",
        "1",
    ]
    made = root / session_id / "made.txt"
    assert made.read_text() == "made\n"
    assert made.stat().st_uid == os.getuid()


async def test_there_is_no_network(box: Sandbox) -> None:
    interfaces = await box.exec("ls /sys/class/net", timeout_s=30)
    connect = await box.exec(
        "python3 -c \"import socket; socket.create_connection(('1.1.1.1', 53), 3)\"", timeout_s=30
    )

    assert interfaces.stdout.split() == ["lo"]
    assert connect.exit_code == 1
    assert "Network is unreachable" in connect.stderr


async def test_the_root_filesystem_is_read_only(box: Sandbox) -> None:
    result = await box.exec(
        "touch /probe; touch /usr/bin/probe; touch /tmp/probe && touch probe && echo writable",
        timeout_s=30,
    )

    assert result.stderr.count("Read-only file system") == 2
    assert result.stdout == "writable\n"


async def test_the_pid_limit_holds(box: Sandbox) -> None:
    limit = await box.exec("cat /sys/fs/cgroup/pids.max", timeout_s=30)
    flood = await box.exec("for i in $(seq 1 200); do sleep 30 & done", timeout_s=30)

    assert limit.stdout.strip() == "64"
    assert "fork" in flood.stderr.lower()


async def test_the_memory_limit_holds(box: Sandbox) -> None:
    limit = await box.exec("cat /sys/fs/cgroup/memory.max", timeout_s=30)
    hog = await box.exec(
        "python3 -c \"x = b'x' * (600 * 1024 * 1024)\"; echo survived", timeout_s=60
    )
    after = await box.exec("echo still here", timeout_s=30)

    assert limit.stdout.strip() == str(256 * 1024 * 1024)
    assert hog.stdout == "survived\n"
    assert "Killed" in hog.stderr
    assert after.stdout == "still here\n"


async def test_a_timeout_kills_the_command_inside_the_container(box: Sandbox) -> None:
    result = await box.exec("sleep 61 & sleep 62; echo not reached", timeout_s=0.5)
    left = await box.exec(PROCESSES, timeout_s=30)

    assert result.timed_out
    assert result.exit_code is None
    assert "not reached" not in result.stdout
    assert "sleep 61" not in left.stdout
    assert "sleep 62" not in left.stdout


async def test_cancelling_kills_the_command_inside_the_container(
    box: Sandbox, root: Path, session_id: str
) -> None:
    task = asyncio.create_task(box.exec("touch started; sleep 63", timeout_s=120))
    await eventually((root / session_id / "started").exists)

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    left = await box.exec(PROCESSES, timeout_s=30)

    assert "sleep 63" not in left.stdout


async def test_output_is_capped_inside_the_container(box: Sandbox) -> None:
    result = await box.exec("seq 1 300000", timeout_s=60, max_output_chars=400)

    assert result.truncated
    assert result.stdout.startswith("1\n2\n3\n")
    assert result.stdout.endswith("299999\n300000\n")
    assert len(result.stdout) < 500


async def test_background_processes_live_on_between_commands(box: Sandbox) -> None:
    started = await box.exec("sleep 64 >/dev/null 2>&1 & echo $! > pid", timeout_s=30)
    checked = await box.exec("kill -0 $(cat pid) && echo alive", timeout_s=30)

    assert started.exit_code == 0
    assert checked.stdout == "alive\n"


async def test_a_command_that_kills_the_guest_is_a_sandbox_fault_and_resets_the_container(
    box: Sandbox,
) -> None:
    await box.write_file("kept.txt", b"kept")

    with pytest.raises(SandboxUnavailable, match="gave no answer"):
        await box.exec("sleep 65 & kill -9 -1", timeout_s=30)
    left = await box.exec(PROCESSES, timeout_s=30)

    assert "sleep 65" not in left.stdout
    assert await box.read_file("kept.txt") == b"kept"


# ---------------------------------------------------------------------------- files


async def test_file_operations_happen_inside_the_container(
    box: Sandbox, root: Path, session_id: str
) -> None:
    await box.write_file("src/app.py", b"print('hi')\n")
    await box.exec(
        "mkdir -p .git/objects && touch .git/objects/x && chmod 755 src/app.py", timeout_s=30
    )
    await box.write_file("src/app.py", b"print('bye')\n")

    assert await box.read_file("/workspace/src/app.py") == b"print('bye')\n"
    assert await box.read_file("src/app.py", max_bytes=5) == b"print"
    assert await box.stat("src/app.py") == DirEntry(path="src/app.py", is_dir=False, size=13)
    assert await box.stat("nothing") is None
    assert [entry.path for entry in await box.walk()] == [".git", "src", "src/app.py"]
    assert (root / session_id / "src" / "app.py").stat().st_mode & 0o777 == 0o755
    with pytest.raises(SandboxError, match="does not exist"):
        await box.read_file("nothing")


async def test_a_planted_link_cannot_reach_a_host_path(
    box: Sandbox, root: Path, session_id: str, tmp_path: Path
) -> None:
    secret = tmp_path / "host-secret.txt"
    secret.write_text("HOST-SECRET")
    planted = await box.exec(
        f"ln -s {secret} host_file; ln -s {tmp_path} host_dir; ln -s /etc/passwd passwd; "
        "ln -s / slash; cat host_file",
        timeout_s=30,
    )
    assert os.readlink(root / session_id / "host_file") == str(secret)
    assert "No such file" in planted.stderr

    for path in ("host_file", "host_dir/host-secret.txt", "passwd", "slash/etc/passwd"):
        with pytest.raises(SandboxError, match="symbolic link"):
            await box.read_file(path)
        with pytest.raises(SandboxError, match="symbolic link"):
            await box.write_file(path, b"overwritten")
        with pytest.raises(SandboxError, match="symbolic link"):
            await box.stat(path)
    with pytest.raises(SandboxError, match="symbolic link"):
        await box.walk("host_dir")

    assert secret.read_text() == "HOST-SECRET"
    assert [(entry.path, entry.is_dir) for entry in await box.walk()] == [
        ("host_dir", False),
        ("host_file", False),
        ("passwd", False),
        ("slash", False),
    ]


@pytest.mark.parametrize("path", ["../x", "/etc/passwd", "a/../../x", "nul\0byte"])
async def test_paths_outside_the_workspace_are_refused(box: Sandbox, path: str) -> None:
    with pytest.raises(SandboxError):
        await box.read_file(path)
    with pytest.raises(SandboxError):
        await box.write_file(path, b"x")


# ---------------------------------------------------------------------------- lifecycle


async def test_an_idle_container_is_stopped_and_restarts_with_its_workspace(
    docker_provider: DockerSandboxProvider, box: Sandbox, session_id: str, clock: FakeClock
) -> None:
    await box.write_file("kept.txt", b"kept")
    await box.exec("touch /tmp/scratch", timeout_s=30)

    clock.advance(599)
    await docker_provider.stop_idle()
    assert running(session_id)

    clock.advance(2)
    await docker_provider.stop_idle()
    assert not running(session_id)

    assert await box.read_file("kept.txt") == b"kept"
    assert running(session_id)
    assert (await box.exec("ls /tmp", timeout_s=30)).stdout == ""


async def test_a_container_running_a_command_is_not_stopped_as_idle(
    docker_provider: DockerSandboxProvider,
    box: Sandbox,
    session_id: str,
    root: Path,
    clock: FakeClock,
) -> None:
    task = asyncio.create_task(box.exec("touch started; sleep 5; echo finished", timeout_s=60))
    await eventually((root / session_id / "started").exists)

    clock.advance(10_000)
    await docker_provider.stop_idle()

    assert (await task).stdout == "finished\n"


async def test_a_second_server_process_shares_the_container_and_its_idle_clock(
    docker_provider: DockerSandboxProvider,
    docker_config: SandboxConfig,
    box: Sandbox,
    session_id: str,
    clock: FakeClock,
) -> None:
    await box.exec("touch /tmp/from-first", timeout_s=30)
    other = DockerSandboxProvider(docker_config, clock=clock)
    try:
        theirs = await other.get(session_id, "tenant_1")
        assert (await theirs.exec("ls /tmp", timeout_s=30)).stdout == "from-first\n"

        clock.advance(500)
        await box.exec("true", timeout_s=30)
        clock.advance(500)
        await other.stop_idle()
        assert running(session_id)

        clock.advance(200)
        await other.stop_idle()
        assert not running(session_id)
        assert (await box.exec("echo back", timeout_s=30)).stdout == "back\n"
    finally:
        await other.close()


async def test_stop_all_stops_every_container_of_its_root_and_no_other(
    docker_provider: DockerSandboxProvider,
    docker_config: SandboxConfig,
    session_id: str,
    root: Path,
    tmp_path: Path,
) -> None:
    other = docker_config.model_copy(update={"root": tmp_path / "other"})
    others_id = f"t{secrets.token_hex(6)}"
    try:
        box = await docker_provider.get(session_id, "tenant_1")
        working = asyncio.create_task(box.exec("touch started; sleep 60", timeout_s=60))
        await (await DockerSandboxProvider(other).get(others_id, "tenant_1")).stat("a.txt")
        await eventually((root / session_id / "started").exists)

        await DockerSandboxProvider(docker_config).stop_all()

        assert not running(session_id)
        assert running(others_id)
        with pytest.raises(SandboxUnavailable):
            await working
    finally:
        remove_containers(other.root)


async def test_no_more_containers_run_at_once_than_the_limit(
    docker_config: SandboxConfig, root: Path, clock: FakeClock
) -> None:
    provider = DockerSandboxProvider(
        docker_config.model_copy(update={"max_running": 2}), clock=clock
    )
    ids = [f"t{secrets.token_hex(6)}" for _ in range(3)]
    wait = "touch started; while [ ! -e go ]; do sleep 0.05; done; rm started go"
    try:
        first, second, third = [await provider.get(session_id, "tenant_1") for session_id in ids]
        for box in (first, second, first):  # the second is now the one unused longest
            clock.advance(10)
            await box.exec("touch /tmp/scratch", timeout_s=30)

        clock.advance(10)
        assert (await third.exec("echo room", timeout_s=30)).stdout == "room\n"
        assert [running(session_id) for session_id in ids] == [True, False, True]
        assert await provider.running() == 2

        working = [asyncio.create_task(box.exec(wait, timeout_s=60)) for box in (first, third)]
        await eventually(lambda: all((root / i / "started").exists() for i in (ids[0], ids[2])))
        with pytest.raises(SandboxBusy):
            await second.stat("a.txt")
        assert [running(session_id) for session_id in ids] == [True, False, True]

        await third.write_file("go", b"")
        await working[1]
        clock.advance(10)
        assert (await second.exec("ls /tmp", timeout_s=30)).stdout == ""  # started afresh
        assert [running(session_id) for session_id in ids] == [True, True, False]
        await first.write_file("go", b"")
        assert (await working[0]).exit_code == 0
    finally:
        await provider.close()
        remove_containers(root)


async def test_a_container_stopped_or_removed_behind_our_back_comes_back(
    box: Sandbox, session_id: str
) -> None:
    await box.write_file("kept.txt", b"kept")

    docker("stop", "-t", "0", f"st-{session_id}")
    assert (await box.exec("cat kept.txt", timeout_s=30)).stdout == "kept"

    docker("rm", "--force", f"st-{session_id}")
    assert await box.read_file("kept.txt") == b"kept"


async def test_a_container_made_with_other_limits_is_replaced(
    docker_provider: DockerSandboxProvider,
    docker_config: SandboxConfig,
    box: Sandbox,
    session_id: str,
) -> None:
    await box.exec("true", timeout_s=30)
    stricter = DockerSandboxProvider(docker_config.model_copy(update={"pids": 32}))
    try:
        theirs = await stricter.get(session_id, "tenant_1")
        limit = await theirs.exec("cat /sys/fs/cgroup/pids.max", timeout_s=30)
    finally:
        await stricter.close()

    assert limit.stdout.strip() == "32"


async def test_destroy_removes_the_container_and_the_files(
    docker_provider: DockerSandboxProvider, box: Sandbox, session_id: str, root: Path
) -> None:
    await box.write_file("a.txt", b"x")
    await box.exec("mkdir locked && touch locked/f && chmod 000 locked", timeout_s=30)
    assert await docker_provider.snapshot(session_id) is not None

    await docker_provider.destroy(session_id)
    await docker_provider.destroy(session_id)

    assert docker("ps", "--all", "--quiet", "--filter", f"name=st-{session_id}") == ""
    assert not (root / session_id).exists()
    assert not (root / ".snapshots" / session_id).exists()
    assert not (root / ".idle" / session_id).exists()


async def test_destroy_removes_a_container_that_another_process_runs(
    docker_config: SandboxConfig, box: Sandbox, session_id: str, root: Path
) -> None:
    """What `singletree tenants delete` does next to a server."""
    await box.write_file("a.txt", b"x")
    assert running(session_id)

    another = DockerSandboxProvider(docker_config)
    await another.destroy(session_id)
    await another.close()

    assert docker("ps", "--all", "--quiet", "--filter", f"name=st-{session_id}") == ""
    assert not (root / session_id).exists()


async def test_close_stops_the_containers_this_process_used(
    docker_config: SandboxConfig, session_id: str
) -> None:
    provider = DockerSandboxProvider(docker_config)
    await (await provider.get(session_id, "tenant_1")).exec("true", timeout_s=30)
    assert running(session_id)

    await provider.close()

    assert not running(session_id)
    docker("rm", "--force", f"st-{session_id}")


async def test_snapshots_of_a_container_workspace_ignore_planted_links(
    docker_provider: DockerSandboxProvider, box: Sandbox, session_id: str, tmp_path: Path
) -> None:
    (tmp_path / "host-secret.txt").write_text("HOST-SECRET")
    await box.exec(f"echo data > real.txt; ln -s {tmp_path}/host-secret.txt leak", timeout_s=30)

    snapshot = await docker_provider.snapshot(session_id)

    assert snapshot is not None
    assert await docker_provider.read_snapshot_file(session_id, snapshot, "real.txt") == b"data\n"
    with pytest.raises(SandboxError, match="symbolic link"):
        await docker_provider.read_snapshot_file(session_id, snapshot, "leak")


# ---------------------------------------------------------------------------- failing closed


async def test_selftest_passes_on_a_host_that_isolates(
    docker_provider: DockerSandboxProvider,
) -> None:
    await docker_provider.selftest()

    assert docker("ps", "--all", "--quiet", "--filter", "name=st-selftest-") == ""
    assert not [
        path for path in docker_provider._root.iterdir() if path.name.startswith(".selftest")
    ]


async def test_selftest_refuses_when_the_image_is_missing(docker_config: SandboxConfig) -> None:
    missing = docker_config.model_copy(update={"image": "st-no-such-image:latest"})
    provider = DockerSandboxProvider(missing)

    with pytest.raises(SandboxUnavailable, match="st-no-such-image:latest cannot be used"):
        await provider.selftest()
    with pytest.raises(SandboxUnavailable, match="No such image"):
        await (await provider.get("t-no-image", "tenant_1")).exec("echo unsandboxed", timeout_s=30)


async def test_selftest_refuses_a_container_that_is_not_confined(
    docker_provider: DockerSandboxProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        docker_driver,
        "_PROBE",
        "echo uid=0; echo interfaces=lo eth0; echo root_options=rw,relatime; "
        "echo pids_max=max; echo memory_max=max; echo CapEff=000001ffffffffff; echo NoNewPrivs=0",
    )

    with pytest.raises(SandboxUnavailable) as refused:
        await docker_provider.selftest()

    for problem in (
        "commands run as uid 0",
        "network interfaces (lo eth0)",
        "root filesystem is writable",
        "the pid limit is max",
        "the memory limit is max",
        "keep Linux capabilities",
        "can gain privileges",
    ):
        assert problem in str(refused.value)


async def test_selftest_refuses_when_the_guest_cannot_run_in_the_image(
    docker_provider: DockerSandboxProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    def without_python(self: DockerSandbox) -> tuple[str, ...]:
        return ("docker", "exec", "--interactive", self.name, "st-no-such-python")

    monkeypatch.setattr(DockerSandbox, "_argv", without_python)

    with pytest.raises(SandboxUnavailable, match="needs a POSIX shell and python3"):
        await docker_provider.selftest()
