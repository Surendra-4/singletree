"""Snapshots: content-addressed, cheap when nothing changed, and never fooled by a link."""

from __future__ import annotations

import logging
import os
import subprocess
import time
from pathlib import Path

import pytest
from sandbox_support import write_latin1_named_file

from singletree.protocols import FileChange, NotFound, SandboxError
from singletree.sandbox import snapshots
from singletree.sandbox.snapshots import SnapshotStore, remove_history, remove_tree

MB = 1024 * 1024


def later() -> int:
    """A clock far enough ahead that every file counts as settled."""
    return time.time_ns() + 60_000_000_000


def rewrite(file: Path, content: str) -> None:
    """Replace a file's content as a command some time after the last snapshot would.

    File systems keep time in ticks of a few milliseconds, so a file written twice within one
    tick, to the same size, looks unchanged. The store guards against that by not trusting a
    file changed in the last two seconds, and `later` switches that guard off. A test that
    writes straight after a snapshot therefore waits here until the file's change time moves.
    """
    before = file.stat().st_ctime_ns
    file.write_text(content)
    deadline = time.monotonic() + 5
    while file.stat().st_ctime_ns == before:
        assert time.monotonic() < deadline, "the change time of the file never moved"
        os.utime(file)


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    return workspace


@pytest.fixture
def store(tmp_path: Path) -> SnapshotStore:
    return SnapshotStore(tmp_path / "snapshots" / "ses_1", 8 * MB, now_ns=later)


def hashed(caplog: pytest.LogCaptureFixture) -> int:
    """How many files the latest snapshot had to read."""
    return [r for r in caplog.records if r.message == "workspace snapshot taken"][-1].hashed


def test_the_id_is_a_hash_of_the_content(store: SnapshotStore, workspace: Path) -> None:
    (workspace / "a.txt").write_text("one")
    first = store.take(workspace)
    again = store.take(workspace)
    rewrite(workspace / "a.txt", "two")
    changed = store.take(workspace)

    assert first is not None
    assert len(first) == 32
    assert again == first
    assert changed != first


def test_unchanged_files_are_not_read_again(
    store: SnapshotStore, workspace: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, logger="singletree.sandbox.snapshots")
    for index in range(20):
        (workspace / f"{index}.txt").write_text(f"file {index}")

    store.take(workspace)
    assert hashed(caplog) == 20
    store.take(workspace)
    assert hashed(caplog) == 0
    (workspace / "3.txt").write_text("file 3, changed")
    store.take(workspace)
    assert hashed(caplog) == 1


def test_a_change_that_keeps_size_and_mtime_is_still_seen(
    store: SnapshotStore, workspace: Path
) -> None:
    file = workspace / "a.txt"
    file.write_text("before")
    status = file.stat()
    first = store.take(workspace)

    rewrite(file, "after!")
    os.utime(file, ns=(status.st_atime_ns, status.st_mtime_ns))
    second = store.take(workspace)

    assert file.stat().st_mtime_ns == status.st_mtime_ns
    assert second is not None
    assert second != first
    assert store.read(second, "a.txt") == b"after!"


def test_a_file_changed_a_moment_ago_is_read_again_next_time(
    tmp_path: Path, workspace: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, logger="singletree.sandbox.snapshots")
    store = SnapshotStore(tmp_path / "snapshots", 8 * MB)
    (workspace / "a.txt").write_text("fresh")

    store.take(workspace)
    store.take(workspace)

    assert hashed(caplog) == 1


def test_links_are_recorded_and_never_followed(
    store: SnapshotStore, workspace: Path, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("TOP-SECRET-BYTES")
    (workspace / "file_link").symlink_to(outside / "secret.txt")
    (workspace / "dir_link").symlink_to(outside)
    (workspace / "passwd").symlink_to("/etc/passwd")

    snapshot = store.take(workspace)

    assert snapshot is not None
    assert store.diff(None, snapshot) == [
        FileChange(path="dir_link", change="added"),
        FileChange(path="file_link", change="added"),
        FileChange(path="passwd", change="added"),
    ]
    with pytest.raises(SandboxError, match="symbolic link"):
        store.read(snapshot, "file_link")
    stored = b"".join(p.read_bytes() for p in (tmp_path / "snapshots").rglob("*") if p.is_file())
    assert b"TOP-SECRET-BYTES" not in stored
    assert b"root:" not in stored


def test_a_file_swapped_for_a_link_while_being_read_is_left_out(
    store: SnapshotStore,
    workspace: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP-SECRET-BYTES")
    (workspace / "swapped").symlink_to(secret)
    real_lstat = os.lstat

    def lstat_from_before_the_swap(path: str, *, dir_fd: int | None = None) -> os.stat_result:
        # What a snapshot sees when a command replaces a file by a link right after the check.
        return real_lstat(secret) if path == "swapped" else real_lstat(path, dir_fd=dir_fd)

    monkeypatch.setattr(snapshots.os, "lstat", lstat_from_before_the_swap)
    snapshot = store.take(workspace)
    monkeypatch.undo()

    assert snapshot is not None
    assert store.diff(None, snapshot) == []
    assert "workspace snapshot taken" in caplog.text
    assert caplog.records[-1].left_out == 1


def test_what_cannot_be_captured_is_left_out_without_hanging(
    store: SnapshotStore, workspace: Path
) -> None:
    os.mkfifo(workspace / "pipe")
    (workspace / "locked.txt").write_text("x")
    (workspace / "locked.txt").chmod(0o000)
    (workspace / "locked_dir").mkdir()
    (workspace / "locked_dir" / "inside.txt").write_text("x")
    (workspace / "locked_dir").chmod(0o000)
    (workspace / "ok.txt").write_text("x")

    snapshot = store.take(workspace)
    (workspace / "locked_dir").chmod(0o700)

    assert snapshot is not None
    assert store.diff(None, snapshot) == [FileChange(path="ok.txt", change="added")]


def test_diff_names_added_modified_and_deleted_files(store: SnapshotStore, workspace: Path) -> None:
    (workspace / "src").mkdir()
    (workspace / "src" / "keep.py").write_text("same")
    (workspace / "src" / "edit.py").write_text("v1")
    (workspace / "gone.txt").write_text("x")
    (workspace / "tool.sh").write_text("#!/bin/sh")
    (workspace / "link").symlink_to("gone.txt")
    older = store.take(workspace)

    rewrite(workspace / "src" / "edit.py", "v2")
    (workspace / "gone.txt").unlink()
    (workspace / "tool.sh").chmod(0o755)
    (workspace / "link").unlink()
    (workspace / "link").symlink_to("src")
    (workspace / "new_dir").mkdir()
    (workspace / "new_dir" / "new.txt").write_text("x")
    newer = store.take(workspace)

    assert older is not None
    assert newer is not None
    assert store.diff(older, newer) == [
        FileChange(path="gone.txt", change="deleted"),
        FileChange(path="link", change="modified"),
        FileChange(path="new_dir/new.txt", change="added"),
        FileChange(path="src/edit.py", change="modified"),
        FileChange(path="tool.sh", change="modified"),
    ]
    assert store.diff(newer, newer) == []
    assert [change.path for change in store.diff(None, older)] == [
        "gone.txt",
        "link",
        "src/edit.py",
        "src/keep.py",
        "tool.sh",
    ]


def test_read_returns_the_content_a_file_had(store: SnapshotStore, workspace: Path) -> None:
    (workspace / "dir").mkdir()
    (workspace / "dir" / "a.txt").write_bytes(b"v1")
    snapshot = store.take(workspace)
    rewrite(workspace / "dir" / "a.txt", "v2")

    assert snapshot is not None
    assert store.read(snapshot, "dir/a.txt") == b"v1"
    assert store.read(snapshot, "/workspace/dir/./a.txt") == b"v1"
    assert store.read(snapshot, "dir/a.txt", max_bytes=1) == b"v"
    with pytest.raises(NotFound):
        store.read(snapshot, "dir/missing.txt")
    with pytest.raises(SandboxError, match="directory"):
        store.read(snapshot, "dir")
    with pytest.raises(SandboxError, match="leaves the workspace"):
        store.read(snapshot, "../index.json")


@pytest.mark.parametrize("snapshot_id", ["0" * 32, "../index", "", "x" * 32, "0" * 31])
def test_unknown_snapshot_ids_are_not_found(store: SnapshotStore, snapshot_id: str) -> None:
    with pytest.raises(NotFound):
        store.read(snapshot_id, "a.txt")
    with pytest.raises(NotFound):
        store.diff(None, snapshot_id)


def test_a_workspace_over_the_limit_is_not_snapshotted_and_that_is_logged(
    tmp_path: Path, workspace: Path, caplog: pytest.LogCaptureFixture
) -> None:
    store = SnapshotStore(tmp_path / "snapshots", 1000, now_ns=later)
    (workspace / "a.bin").write_bytes(b"x" * 600)
    assert store.take(workspace) is not None
    assert "workspace over the snapshot limit, not recorded" not in caplog.messages

    (workspace / "b.bin").write_bytes(b"x" * 600)
    assert store.take(workspace) is None
    (refusal,) = [r for r in caplog.records if r.message.startswith("workspace over the snapshot")]
    assert (refusal.levelname, refusal.workspace) == ("WARNING", "workspace")
    assert (refusal.bytes_read, refusal.max_bytes) == (600, 1000)

    (workspace / "b.bin").unlink()
    (workspace / "a.bin").write_bytes(b"x" * 1001)
    assert store.take(workspace) is None


def test_a_workspace_with_too_many_entries_is_not_snapshotted(
    store: SnapshotStore, workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(snapshots, "_MAX_ENTRIES", 3)
    for index in range(3):
        (workspace / f"{index}.txt").write_text("")
    assert store.take(workspace) is not None

    (workspace / "one-more.txt").write_text("")
    assert store.take(workspace) is None


def test_restore_brings_back_bytes_modes_links_and_empty_directories(
    store: SnapshotStore, workspace: Path, tmp_path: Path
) -> None:
    (workspace / "bin").mkdir()
    (workspace / "bin" / "tool").write_bytes(bytes(range(256)))
    (workspace / "bin" / "tool").chmod(0o755)
    (workspace / "private.key").write_text("k")
    (workspace / "private.key").chmod(0o600)
    (workspace / "empty").mkdir()
    (workspace / "frozen").mkdir()
    (workspace / "frozen" / "f.txt").write_text("f")
    (workspace / "frozen").chmod(0o555)
    (workspace / "link").symlink_to("bin/tool")
    (workspace / "away").symlink_to("/etc/passwd")
    write_latin1_named_file(workspace, "odd name")
    snapshot = store.take(workspace)
    restored = tmp_path / "restored"

    store.restore(snapshot, restored, SnapshotStore(tmp_path / "heir", 8 * MB))
    kept = (restored / "bin" / "tool", restored / "private.key", restored / "frozen", restored)
    modes = {path.name: path.stat().st_mode & 0o777 for path in kept}
    (workspace / "frozen").chmod(0o755)
    (restored / "frozen").chmod(0o755)

    assert (restored / "bin" / "tool").read_bytes() == bytes(range(256))
    assert modes == {"tool": 0o755, "private.key": 0o600, "frozen": 0o555, "restored": 0o700}
    assert (restored / "empty").is_dir()
    assert (restored / "frozen" / "f.txt").read_text() == "f"
    assert os.readlink(restored / "link") == "bin/tool"
    assert os.readlink(restored / "away") == "/etc/passwd"
    assert b"caf\xe9.txt" in os.listdir(os.fsencode(restored))


def test_a_restored_file_is_a_copy_so_changing_it_leaves_the_snapshot_alone(
    store: SnapshotStore, workspace: Path, tmp_path: Path
) -> None:
    (workspace / "a.txt").write_text("original")
    snapshot = store.take(workspace)
    restored = tmp_path / "restored"
    heir = SnapshotStore(tmp_path / "heir", 8 * MB)
    assert snapshot is not None

    store.restore(snapshot, restored, heir)
    with (restored / "a.txt").open("a") as file:
        file.write(" and more")

    assert store.read(snapshot, "a.txt") == b"original"
    assert heir.read(snapshot, "a.txt") == b"original"


def test_restore_hands_the_history_to_the_new_session(
    store: SnapshotStore, workspace: Path, tmp_path: Path
) -> None:
    (workspace / "a.txt").write_text("v1")
    first = store.take(workspace)
    rewrite(workspace / "a.txt", "v2")
    second = store.take(workspace)
    heir = SnapshotStore(tmp_path / "heir", 8 * MB)
    assert first is not None
    assert second is not None

    store.restore(first, tmp_path / "restored", heir)
    remove_tree(tmp_path / "snapshots")

    assert heir.diff(first, second) == [FileChange(path="a.txt", change="modified")]
    assert heir.read(second, "a.txt") == b"v2"
    assert heir.take(tmp_path / "restored") == first


def test_restore_of_no_snapshot_makes_an_empty_workspace(
    store: SnapshotStore, tmp_path: Path
) -> None:
    store.restore(None, tmp_path / "new" / "ses_2", SnapshotStore(tmp_path / "heir", 8 * MB))

    assert list((tmp_path / "new" / "ses_2").iterdir()) == []
    assert list((tmp_path / "new").iterdir()) == [tmp_path / "new" / "ses_2"]


def test_restore_refuses_to_replace_a_workspace_that_has_files(
    store: SnapshotStore, workspace: Path, tmp_path: Path
) -> None:
    (workspace / "a.txt").write_text("x")
    snapshot = store.take(workspace)
    heir = SnapshotStore(tmp_path / "heir", 8 * MB)
    (tmp_path / "taken").mkdir()
    (tmp_path / "taken" / "mine.txt").write_text("keep me")
    (tmp_path / "unused").mkdir()

    with pytest.raises(SandboxError, match="already has a workspace"):
        store.restore(snapshot, tmp_path / "taken", heir)
    with pytest.raises(NotFound):
        store.restore("0" * 32, tmp_path / "other", heir)
    store.restore(snapshot, tmp_path / "unused", heir)

    assert (tmp_path / "taken" / "mine.txt").read_text() == "keep me"
    assert (tmp_path / "unused" / "a.txt").read_text() == "x"
    assert not (tmp_path / "other").exists()
    assert not [p for p in tmp_path.iterdir() if p.name.startswith(".restore-")]


def test_a_damaged_index_only_costs_a_rehash(
    store: SnapshotStore, workspace: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, logger="singletree.sandbox.snapshots")
    (workspace / "a.txt").write_text("x")
    first = store.take(workspace)
    (tmp_path / "snapshots" / "ses_1" / "index.json").write_text("{not json")

    assert store.take(workspace) == first
    assert hashed(caplog) == 1


def test_remove_tree_deletes_directories_left_without_permissions(tmp_path: Path) -> None:
    tree = tmp_path / "tree"
    (tree / "locked" / "deeper").mkdir(parents=True)
    (tree / "locked" / "deeper" / "f.txt").write_text("x")
    (tree / "locked" / "deeper").chmod(0o000)
    (tree / "locked").chmod(0o500)
    (tree / "link").symlink_to(tmp_path)

    remove_tree(tree)
    remove_tree(tree)

    assert not tree.exists()
    assert tmp_path.exists()


@pytest.mark.parametrize("name", ["open", "fchmod", "listdir", "rename", "unlink", "rmdir"])
@pytest.mark.parametrize("nth", [1, 2, 3])
def test_remove_tree_does_not_mind_another_process_that_removes_the_same_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, nth: int
) -> None:
    tree = tmp_path / "tree"
    (tree / "deeper" / "deepest").mkdir(parents=True)
    for place in (tree, tree / "deeper", tree / "deeper" / "deepest"):
        (place / "f.txt").write_text("x")
    real, calls = getattr(os, name), 0

    def overtaken(*args: object, **kwargs: object) -> object:
        nonlocal calls
        calls += 1
        if calls == nth:
            subprocess.run(["rm", "-rf", str(tree)], check=True)
        return real(*args, **kwargs)

    monkeypatch.setattr(snapshots.os, name, overtaken)

    remove_tree(tree)

    assert not tree.exists()


def nest(directory: Path, levels: int, name: str) -> None:
    """Directories in each other with a file at the bottom, as a command makes them that goes
    down with `cd`: the whole path can be longer than any system call takes."""
    here = os.open(directory, os.O_RDONLY)
    for _ in range(levels):
        os.mkdir(name, dir_fd=here)
        below = os.open(name, os.O_RDONLY, dir_fd=here)
        os.close(here)
        here = below
    with os.fdopen(os.open("bottom.txt", os.O_CREAT | os.O_WRONLY, dir_fd=here), "w") as file:
        file.write("deep")
    os.close(here)


@pytest.mark.parametrize(
    ("levels", "name"), [(60, "n" * 200), (5000, "d")], ids=["long names", "many levels"]
)
def test_remove_tree_reaches_what_is_too_deep_for_a_path(
    tmp_path: Path, levels: int, name: str
) -> None:
    tree = tmp_path / "tree"
    tree.mkdir()
    nest(tree, levels, name)

    remove_tree(tree)

    assert list(tmp_path.iterdir()) == []


def test_a_snapshot_holds_paths_longer_than_a_path_may_be_and_they_are_restored(
    store: SnapshotStore, workspace: Path, tmp_path: Path
) -> None:
    nest(workspace, 60, "n" * 200)
    snapshot = store.take(workspace)
    heir = SnapshotStore(tmp_path / "heir", 8 * MB)

    store.restore(snapshot, tmp_path / "restored", heir)

    assert snapshot is not None
    ((path, change),) = [(c.path, c.change) for c in store.diff(None, snapshot)]
    assert (len(path), change) == (60 * 201 + len("bottom.txt"), "added")
    assert heir.take(tmp_path / "restored") == snapshot  # which is a hash of everything in it


def test_a_history_that_is_deleted_loses_its_name_before_any_of_its_parts(
    store: SnapshotStore, workspace: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A fork copies it by name: it gets the whole, or finds nothing."""
    (workspace / "a.txt").write_text("x")
    store.take(workspace)
    history = tmp_path / "snapshots" / "ses_1"
    (tmp_path / "snapshots" / ".deleted-ses_1" / "left").mkdir(parents=True)
    named: list[bool] = []
    unlink = os.unlink

    def noting(*args: object, **kwargs: object) -> None:
        if "dir_fd" in kwargs:  # a file of the history, not what is left of an earlier deletion
            named.append(history.exists())
        unlink(*args, **kwargs)

    monkeypatch.setattr(snapshots.os, "unlink", noting)

    remove_history(history)
    remove_history(history)

    assert named
    assert not any(named)
    assert list((tmp_path / "snapshots").iterdir()) == []
