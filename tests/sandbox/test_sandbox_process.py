"""The `unsafe-process` driver through the `Sandbox` interface: commands, files, path escapes."""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

import pytest
from sandbox_support import eventually, process_alive, write_latin1_named_file

from singletree.protocols import DirEntry, Sandbox, SandboxError, SandboxUnavailable
from singletree.sandbox import link

# ---------------------------------------------------------------------------- commands


async def test_exec_reports_streams_exit_code_and_duration(sandbox: Sandbox) -> None:
    result = await sandbox.exec("echo out; echo err >&2; exit 3", timeout_s=30)

    assert (result.stdout, result.stderr, result.exit_code) == ("out\n", "err\n", 3)
    assert not result.timed_out
    assert not result.truncated
    assert result.duration_ms > 0


async def test_exec_runs_at_the_workspace_root(sandbox: Sandbox, workspace: Path) -> None:
    assert (await sandbox.exec("pwd", timeout_s=30)).stdout.strip() == str(workspace)


async def test_exec_gives_a_command_no_input(sandbox: Sandbox) -> None:
    assert (await sandbox.exec("cat", timeout_s=30)).stdout == ""


async def test_exec_does_not_pass_the_servers_environment(
    sandbox: Sandbox, workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TEST_SINGLETREE_SECRET", "hunter2")

    result = await sandbox.exec("env", timeout_s=30)

    assert "hunter2" not in result.stdout
    assert f"HOME={workspace}" in result.stdout.splitlines()


async def test_running_python_leaves_no_cache_in_the_workspace(
    sandbox: Sandbox, workspace: Path
) -> None:
    """A cache would be recorded by every snapshot and shown as a changed file."""
    (workspace / "mod.py").write_text("X = 1\n")

    result = await sandbox.exec(
        f"{sys.executable} -c 'import mod; print(mod.X)'; echo $PYTEST_ADDOPTS", timeout_s=30
    )

    assert result.stdout.splitlines() == ["1", "-p no:cacheprovider"]
    assert os.listdir(workspace) == ["mod.py"]


async def test_exec_replaces_bytes_that_are_not_text(sandbox: Sandbox) -> None:
    result = await sandbox.exec(r"printf 'a\377b'", timeout_s=30)

    assert result.stdout == "a\ufffdb"


async def test_a_command_killed_by_a_signal_has_no_exit_code(sandbox: Sandbox) -> None:
    result = await sandbox.exec("kill -9 $$", timeout_s=30)

    assert result.exit_code is None
    assert not result.timed_out


async def test_a_command_that_kills_the_guest_is_a_sandbox_fault_not_a_result(
    sandbox: Sandbox, caplog: pytest.LogCaptureFixture
) -> None:
    with pytest.raises(SandboxUnavailable, match="gave no answer"):
        await sandbox.exec("kill -9 $PPID", timeout_s=30)

    assert "sandbox guest gave no reply" in caplog.messages
    assert (await sandbox.exec("echo back", timeout_s=30)).stdout == "back\n"


async def test_a_guest_that_does_not_answer_in_time_is_a_sandbox_fault_and_is_logged(
    sandbox: Sandbox, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(link, "_EXEC_GRACE_S", -0.95)  # the host stops waiting after 50 ms

    with pytest.raises(SandboxUnavailable, match="nothing within"):
        await sandbox.exec("sleep 30", timeout_s=1)

    assert "sandbox guest gave no reply in time" in caplog.messages


async def test_timeout_kills_the_whole_process_group(sandbox: Sandbox, workspace: Path) -> None:
    result = await sandbox.exec("sleep 60 & echo $! > child.pid; wait", timeout_s=0.5)

    assert result.timed_out
    assert result.exit_code is None
    child = int((workspace / "child.pid").read_text())
    await eventually(lambda: not process_alive(child))


async def test_stray_processes_end_when_the_command_returns(
    sandbox: Sandbox, workspace: Path
) -> None:
    result = await sandbox.exec("sleep 60 & echo $! > child.pid", timeout_s=30)

    assert result.exit_code == 0
    assert result.duration_ms < 20_000
    child = int((workspace / "child.pid").read_text())
    await eventually(lambda: not process_alive(child))


async def test_cancelling_exec_kills_the_command(sandbox: Sandbox, workspace: Path) -> None:
    pid_file = workspace / "child.pid"
    task = asyncio.create_task(sandbox.exec("sleep 60 & echo $! > child.pid; wait", timeout_s=60))
    await eventually(lambda: pid_file.exists() and pid_file.read_text() != "")

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    await eventually(lambda: not process_alive(int(pid_file.read_text())))


async def test_output_over_the_cap_keeps_head_and_tail(sandbox: Sandbox) -> None:
    command = "seq 1 100000; seq 1 100000 >&2"
    result = await sandbox.exec(command, timeout_s=60, max_output_chars=200)

    assert result.truncated
    for stream in (result.stdout, result.stderr):
        assert stream.startswith("1\n2\n3\n")
        assert stream.endswith("99999\n100000\n")
        assert "bytes dropped" in stream
        assert len(stream) < 300


async def test_output_at_the_cap_is_whole(sandbox: Sandbox) -> None:
    result = await sandbox.exec("printf 0123456789", timeout_s=30, max_output_chars=10)

    assert result.stdout == "0123456789"
    assert not result.truncated


# ---------------------------------------------------------------------------- files


async def test_write_creates_parents_and_read_returns_the_bytes(
    sandbox: Sandbox, workspace: Path
) -> None:
    data = bytes(range(256))

    await sandbox.write_file("deep/er/file.bin", data)

    assert (workspace / "deep/er/file.bin").read_bytes() == data
    assert await sandbox.read_file("deep/er/file.bin") == data
    assert await sandbox.read_file("/workspace/deep/er/file.bin") == data


async def test_write_replaces_content_and_keeps_the_mode(sandbox: Sandbox, workspace: Path) -> None:
    script = workspace / "run.sh"
    script.write_text("a much longer first version")
    script.chmod(0o755)

    await sandbox.write_file("run.sh", b"short")

    assert script.read_bytes() == b"short"
    assert script.stat().st_mode & 0o777 == 0o755


async def test_read_stops_at_max_bytes(sandbox: Sandbox) -> None:
    await sandbox.write_file("f", b"0123456789")

    assert await sandbox.read_file("f", max_bytes=4) == b"0123"


async def test_file_operations_say_what_is_wrong(sandbox: Sandbox, workspace: Path) -> None:
    (workspace / "dir").mkdir()
    (workspace / "file").write_text("x")
    os.mkfifo(workspace / "pipe")

    with pytest.raises(SandboxError, match=r"^missing does not exist\.$"):
        await sandbox.read_file("missing")
    with pytest.raises(SandboxError, match=r"^dir is a directory, not a file\.$"):
        await sandbox.read_file("dir")
    with pytest.raises(SandboxError, match=r"^dir is a directory, not a file\.$"):
        await sandbox.write_file("dir", b"x")
    with pytest.raises(SandboxError, match="A parent of file/under is a file"):
        await sandbox.write_file("file/under", b"x")
    with pytest.raises(SandboxError, match="pipe is not a regular file"):
        await sandbox.read_file("pipe")
    with pytest.raises(SandboxError, match="pipe"):
        await sandbox.write_file("pipe", b"x")


async def test_stat_describes_files_and_directories(sandbox: Sandbox, workspace: Path) -> None:
    (workspace / "dir").mkdir()
    (workspace / "dir" / "f.txt").write_text("12345")

    assert await sandbox.stat("./dir/f.txt") == DirEntry(path="dir/f.txt", is_dir=False, size=5)
    assert await sandbox.stat("dir") == DirEntry(path="dir", is_dir=True)
    assert await sandbox.stat(".") == DirEntry(path=".", is_dir=True)
    assert await sandbox.stat("dir/nothing") is None
    assert await sandbox.stat("dir/f.txt/under") is None


async def test_walk_lists_nearest_levels_first_and_skips_vendored_trees(
    sandbox: Sandbox, workspace: Path
) -> None:
    for path in ("b.txt", "a/x.txt", "a/deep/y.txt", ".git/HEAD", "node_modules/pkg/index.js"):
        (workspace / path).parent.mkdir(parents=True, exist_ok=True)
        (workspace / path).write_text("12")

    entries = await sandbox.walk()

    assert [entry.path for entry in entries] == [
        ".git",
        "a",
        "b.txt",
        "node_modules",
        "a/deep",
        "a/x.txt",
        "a/deep/y.txt",
    ]
    assert entries[1] == DirEntry(path="a", is_dir=True)
    assert entries[2] == DirEntry(path="b.txt", is_dir=False, size=2)


async def test_walk_of_a_subdirectory_keeps_workspace_relative_paths(
    sandbox: Sandbox, workspace: Path
) -> None:
    (workspace / "a/deep").mkdir(parents=True)
    (workspace / "a/deep/y.txt").write_text("")

    assert [entry.path for entry in await sandbox.walk("a")] == ["a/deep", "a/deep/y.txt"]


async def test_walk_cut_short_still_has_every_shallow_entry(
    sandbox: Sandbox, workspace: Path
) -> None:
    for name in ("a", "b", "c"):
        (workspace / name).mkdir()
        for index in range(5):
            (workspace / name / f"{index}.txt").write_text("")

    entries = await sandbox.walk(max_entries=4)

    assert [entry.path for entry in entries] == ["a", "b", "c", "a/0.txt"]


async def test_walk_of_an_unreadable_directory_says_so_instead_of_listing_it_as_empty(
    sandbox: Sandbox, workspace: Path
) -> None:
    (workspace / "locked").mkdir()
    (workspace / "locked" / "hidden.txt").write_text("x")
    (workspace / "locked").chmod(0o000)
    try:
        with pytest.raises(SandboxError, match=r"^Cannot list locked: Permission denied\.$"):
            await sandbox.walk("locked")
    finally:
        (workspace / "locked").chmod(0o700)


async def test_walk_lists_an_unreadable_directory_below_without_its_contents_and_logs_it(
    sandbox: Sandbox, workspace: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (workspace / "locked").mkdir()
    (workspace / "locked" / "hidden.txt").write_text("x")
    (workspace / "open.txt").write_text("x")
    (workspace / "locked").chmod(0o000)
    try:
        entries = await sandbox.walk()
    finally:
        (workspace / "locked").chmod(0o700)

    assert [(entry.path, entry.is_dir) for entry in entries] == [
        ("locked", True),
        ("open.txt", False),
    ]
    logged = [r for r in caplog.records if "could not be read" in r.message]
    assert [(r.path, r.directories) for r in logged] == [(".", 1)]


async def test_walk_refuses_what_is_not_a_directory(sandbox: Sandbox, workspace: Path) -> None:
    (workspace / "file").write_text("x")

    with pytest.raises(SandboxError, match="file is a file, not a directory"):
        await sandbox.walk("file")
    with pytest.raises(SandboxError, match="missing does not exist"):
        await sandbox.walk("missing")


async def test_file_names_that_are_not_utf8_do_not_break_a_listing(
    sandbox: Sandbox, workspace: Path
) -> None:
    write_latin1_named_file(workspace, "x")

    assert [entry.path for entry in await sandbox.walk()] == ["caf\ufffd.txt"]


# ---------------------------------------------------------------------------- escapes


@pytest.fixture
def outside(tmp_path: Path, workspace: Path, sandbox: Sandbox) -> Path:
    """A directory next to the workspaces holding a secret, with links to it planted inside."""
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("the secret")
    (workspace / "passwd").symlink_to("/etc/passwd")
    (workspace / "secret").symlink_to(outside / "secret.txt")
    (workspace / "dir").symlink_to(outside)
    (workspace / "fresh").symlink_to(outside / "fresh.txt")
    return outside


ESCAPES = [
    "../outside/secret.txt",
    "a/../../outside/secret.txt",
    "/etc/passwd",
    "/workspace/../outside/secret.txt",
    "passwd",
    "secret",
    "dir/secret.txt",
    "nul\0byte",
]


@pytest.mark.parametrize("path", ESCAPES)
async def test_reading_outside_the_workspace_is_refused(
    sandbox: Sandbox, outside: Path, path: str
) -> None:
    with pytest.raises(SandboxError):
        await sandbox.read_file(path)
    with pytest.raises(SandboxError):
        await sandbox.stat(path)


@pytest.mark.parametrize("path", [*ESCAPES, "fresh", "dir/new.txt", "../new.txt"])
async def test_writing_outside_the_workspace_is_refused(
    sandbox: Sandbox, outside: Path, path: str
) -> None:
    with pytest.raises(SandboxError):
        await sandbox.write_file(path, b"overwritten")

    assert (outside / "secret.txt").read_text() == "the secret"
    assert os.listdir(outside) == ["secret.txt"]
    assert not (outside.parent / "new.txt").exists()


@pytest.mark.parametrize("path", ["..", "/etc", "dir", "nul\0byte"])
async def test_listing_outside_the_workspace_is_refused(
    sandbox: Sandbox, outside: Path, path: str
) -> None:
    with pytest.raises(SandboxError):
        await sandbox.walk(path)


async def test_walk_lists_links_without_entering_them(sandbox: Sandbox, outside: Path) -> None:
    entries = await sandbox.walk()

    assert [(entry.path, entry.is_dir) for entry in entries] == [
        ("dir", False),
        ("fresh", False),
        ("passwd", False),
        ("secret", False),
    ]


async def test_links_that_stay_inside_are_followed(sandbox: Sandbox, workspace: Path) -> None:
    (workspace / "real").mkdir()
    (workspace / "real" / "f.txt").write_text("inside")
    (workspace / "alias").symlink_to("real")

    assert await sandbox.read_file("alias/f.txt") == b"inside"
    await sandbox.write_file("alias/g.txt", b"new")
    assert (workspace / "real" / "g.txt").read_bytes() == b"new"


async def test_the_harness_directory_is_an_ordinary_path_to_the_sandbox(
    sandbox: Sandbox, workspace: Path
) -> None:
    await sandbox.write_file(".singletree/bench/grader.sh", b"exit 0\n")

    assert (workspace / ".singletree/bench/grader.sh").read_bytes() == b"exit 0\n"
    assert await sandbox.read_file(".singletree/bench/grader.sh") == b"exit 0\n"


async def test_a_path_too_long_for_the_filesystem_is_refused_not_a_fault(sandbox: Sandbox) -> None:
    long_name = "n" * 300
    long_path = "/".join(["d" * 200] * 30)

    for path in (long_name, long_path):
        with pytest.raises(SandboxError, match="File name too long"):
            await sandbox.read_file(path)
        with pytest.raises(SandboxError, match="File name too long"):
            await sandbox.write_file(path, b"x")
        with pytest.raises(SandboxError, match="File name too long"):
            await sandbox.stat(path)
