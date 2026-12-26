"""Copying the files of sessions, whatever a session has put among them."""

from __future__ import annotations

import errno
import os
from pathlib import Path

import pytest

from singletree.backup.files import copy_sessions, replace_sessions, sessions_in
from singletree.sandbox.snapshots import SnapshotStore

SESSION, OTHER = "ses_1", "ses_2"


@pytest.fixture
def root(tmp_path: Path) -> Path:
    (tmp_path / "root" / SESSION).mkdir(parents=True)
    return tmp_path / "root"


@pytest.fixture
def workspace(root: Path) -> Path:
    return root / SESSION


@pytest.fixture
def copy(tmp_path: Path) -> Path:
    return tmp_path / "copy"


def test_files_keep_their_content_mode_time_and_links(
    root: Path, workspace: Path, copy: Path
) -> None:
    (workspace / "src").mkdir()
    script = workspace / "src" / "run.sh"
    script.write_text("echo hi\n")
    script.chmod(0o755)
    os.utime(script, ns=(1, 1_700_000_000_123_456_789))
    (workspace / "latest").symlink_to("/workspace/src/run.sh")
    (workspace / "src").chmod(0o555)

    tallies = copy_sessions(root, copy, [SESSION])

    copied = copy / SESSION / "src" / "run.sh"
    assert copied.read_text() == "echo hi\n"
    assert copied.stat().st_mode & 0o777 == 0o755
    assert copied.stat().st_mtime_ns == 1_700_000_000_123_456_789
    assert copied.parent.stat().st_mode & 0o777 == 0o555
    assert os.readlink(copy / SESSION / "latest") == "/workspace/src/run.sh"
    assert (tallies[SESSION].files, tallies[SESSION].left_out) == (1, 0)


def test_nothing_outside_a_workspace_is_copied_through_a_link(
    root: Path, workspace: Path, copy: Path, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret").write_text("the server's")
    (workspace / "file").symlink_to(outside / "secret")
    (workspace / "directory").symlink_to(outside)

    copy_sessions(root, copy, [SESSION])

    assert (copy / SESSION / "file").is_symlink()
    assert (copy / SESSION / "directory").is_symlink()


def test_what_cannot_be_copied_is_counted_and_costs_nothing_else(
    root: Path, workspace: Path, copy: Path
) -> None:
    os.mkfifo(workspace / "pipe")
    (workspace / "locked").write_text("x")
    (workspace / "locked").chmod(0)
    deep = os.open(workspace, os.O_RDONLY)
    for _ in range(200):  # by descriptor, as a command does it whose path would be too long
        os.mkdir("d" * 200, dir_fd=deep)
        below = os.open("d" * 200, os.O_RDONLY, dir_fd=deep)
        os.close(deep)
        deep = below
    os.close(deep)
    (workspace / "zz.txt").write_text("still here")
    (root / OTHER).mkdir()
    (root / OTHER / "a.txt").write_text("another session's")

    tallies = copy_sessions(root, copy, [SESSION, OTHER])

    assert tallies[SESSION].left_out == 3
    assert (copy / SESSION / "zz.txt").read_text() == "still here"
    assert (copy / OTHER / "a.txt").read_text() == "another session's"


def test_a_workspace_that_took_its_own_permissions_away_does_not_stop_the_copy(
    root: Path, workspace: Path, copy: Path
) -> None:
    (root / OTHER).mkdir()
    (root / OTHER / "a.txt").write_text("read-only")
    (root / OTHER).chmod(0o500)
    workspace.chmod(0)

    tallies = copy_sessions(root, copy, [SESSION, OTHER])
    workspace.chmod(0o700)

    assert (tallies[SESSION].left_out, tallies[OTHER].left_out) == (1, 0)
    assert (copy / OTHER).stat().st_mode & 0o777 == 0o700  # or it could not be moved into place


def test_a_huge_file_that_is_nothing_but_a_hole_takes_no_space(
    root: Path, workspace: Path, copy: Path
) -> None:
    size = 8 * 1024**3
    with (workspace / "disk.img").open("wb") as file:
        file.truncate(size)
        file.seek(size // 2)
        file.write(b"data in the middle")

    copy_sessions(root, copy, [SESSION])

    copied = copy / SESSION / "disk.img"
    assert copied.stat().st_size == size
    assert copied.stat().st_blocks * 512 < 1024 * 1024
    with copied.open("rb") as file:
        file.seek(size // 2)
        assert file.read(18) == b"data in the middle"


def test_a_full_disk_ends_the_copy(
    root: Path, workspace: Path, copy: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (workspace / "a.txt").write_text("a")

    def full(fd: int, data: bytes, offset: int) -> int:
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

    monkeypatch.setattr(os, "pwrite", full)

    with pytest.raises(OSError, match="No space left"):
        copy_sessions(root, copy, [SESSION])


def test_recorded_workspaces_stay_shared_between_a_session_and_its_fork(
    root: Path, workspace: Path, copy: Path
) -> None:
    def store(root: Path, session_id: str) -> SnapshotStore:
        return SnapshotStore(root / ".snapshots" / session_id, 1024 * 1024)

    (workspace / "a.txt").write_text("recorded")
    snapshot_id = store(root, SESSION).take(workspace)
    assert snapshot_id is not None
    store(root, SESSION).restore(snapshot_id, root / OTHER, store(root, OTHER))

    tallies = copy_sessions(root, copy, [SESSION, OTHER])

    for session_id in (SESSION, OTHER):
        assert store(copy, session_id).read(snapshot_id, "a.txt") == b"recorded"
        assert tallies[session_id].files == 3  # the file, its recorded content, the manifest
    (first,) = (copy / ".snapshots" / SESSION / "blobs").iterdir()
    (second,) = (copy / ".snapshots" / OTHER / "blobs").iterdir()
    assert first.samefile(second)


def test_a_session_without_files_and_a_root_that_does_not_exist_are_no_error(
    root: Path, copy: Path, tmp_path: Path
) -> None:
    assert copy_sessions(root, copy, [OTHER])[OTHER].files == 0
    assert copy_sessions(tmp_path / "never used", tmp_path / "second copy", [OTHER]) == {}
    assert sessions_in(tmp_path / "second copy") == set()


def test_replacing_the_sessions_of_a_root_leaves_what_is_not_a_session(
    root: Path, workspace: Path, copy: Path
) -> None:
    (workspace / "old.txt").write_text("old")
    (root / ".snapshots" / SESSION).mkdir(parents=True)
    (root / "Documents").mkdir()
    (copy / OTHER).mkdir(parents=True)
    (copy / OTHER / "new.txt").write_text("new")

    replace_sessions(root, copy)

    assert sessions_in(root) == {OTHER}
    assert (root / OTHER / "new.txt").read_text() == "new"
    assert (root / "Documents").is_dir()
