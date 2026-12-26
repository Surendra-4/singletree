"""Copies the files of sessions between a sandbox root and a backup, which has the same layout.

A workspace is hostile input, and commands may be running in it while it is copied. So the copy
goes from directory descriptor to directory descriptor and opens nothing through a link:
whatever a command swaps in underneath, no byte from outside the workspace gets into a backup.
Nor can one session keep the others from being copied: what cannot be copied of it is counted
and left out, and only a fault of a disk ends the copy.
"""

from __future__ import annotations

import contextlib
import errno
import os
import stat
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

from singletree.sandbox.snapshots import remove_tree
from singletree.sandbox.workspaces import is_session_id

_SNAPSHOTS = ".snapshots"
# The manifests go first: every one that is copied then has all its blobs, even when the
# session records its workspace meanwhile. The index beside them is a cache that a copy, having
# other file times, could not use.
_RECORDED = ("manifests", "blobs")
_MAX_DEPTH = 128  # directories nested deeper are left out, as they are by snapshots
_CHUNK = 1024 * 1024
_OPEN_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
# O_NONBLOCK: a file swapped for a FIFO must fail the regular-file test, not wait for a writer.
_OPEN_FILE = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
_CREATE_FILE = os.O_WRONLY | os.O_CREAT | os.O_EXCL
_DISK_FAULTS = (errno.EIO, errno.ENOSPC, errno.EDQUOT, errno.EROFS)


@dataclass(slots=True)
class Tally:
    """What was copied of one session."""

    files: int = 0
    size: int = 0
    left_out: int = 0
    deleted: bool = False  # what it had recorded vanished during the copy


def sessions_in(root: Path) -> set[str]:
    """The sessions that have files under `root`. Only names a session id can have count, so
    that nothing else someone keeps there is ever taken for a session."""
    return {
        entry.name
        for directory in (root, root / _SNAPSHOTS)
        if directory.is_dir()
        for entry in directory.iterdir()
        if entry.name.startswith("ses_") and is_session_id(entry.name)
    }


def copy_sessions(source: Path, target: Path, session_ids: Iterable[str]) -> dict[str, Tally]:
    """Copy the workspace and the recorded workspaces of each session to `target`, a directory
    that holds none of them yet. A session without files is no error: it never used any."""
    tallies: dict[str, Tally] = {}
    # Forks share recorded files with their parent as hard links, and so do their copies. The
    # name of such a file is the hash of its content, so equal names are equal files.
    shared: dict[str, Path] = {}
    target.mkdir(mode=0o700, exist_ok=True)
    if not source.is_dir():
        return {}  # no session has used a file yet
    for session_id in session_ids:
        tallies[session_id] = tally = Tally()
        _copy_children(source, target, [session_id], tally)
        try:
            for part in _RECORDED:
                where = Path(_SNAPSHOTS, session_id, part)
                _copy_recorded(source / where, target / where, shared, tally)
        except FileNotFoundError:  # unlike a workspace, this shrinks only when a session goes
            tally.deleted = True
    return tallies


def replace_sessions(root: Path, incoming: Path) -> None:
    """Delete the files of every session under `root` and move in those under `incoming`,
    which is on the same filesystem."""
    for session_id in sessions_in(root):
        remove_tree(root / session_id)
        remove_tree(root / _SNAPSHOTS / session_id)
    (root / _SNAPSHOTS).mkdir(mode=0o700, exist_ok=True)
    for session_id in sessions_in(incoming):
        for where in (Path(session_id), Path(_SNAPSHOTS, session_id)):
            if (incoming / where).is_dir():
                os.rename(incoming / where, root / where)


def _copy_recorded(source: Path, target: Path, shared: dict[str, Path], tally: Tally) -> None:
    """Raises FileNotFoundError when the directory, or a file it listed, is deleted meanwhile."""
    if not source.is_dir():
        return
    target.mkdir(mode=0o700, parents=True)
    alone: list[str] = []
    for name in os.listdir(source):
        if name in shared:
            # Where the filesystem has no hard links, or no room for one more, it is a copy.
            with contextlib.suppress(OSError):
                os.link(shared[name], target / name)
                tally.files += 1
                continue
        alone.append(name)
    _copy_children(source, target, alone, tally)
    for name in alone:
        copy = target / name
        if (source / name).stat().st_nlink > 1 and copy.is_file():  # it may have been left out
            shared[name] = copy


def _copy_children(source: Path, target: Path, names: Iterable[str], tally: Tally) -> None:
    with _opened(source, _OPEN_DIR) as from_, _opened(target, _OPEN_DIR) as to:
        for name in names:
            _copy_entry(from_, to, name, 0, tally)


def _copy_entry(source: int, target: int, name: str, depth: int, tally: Tally) -> None:
    try:
        status = os.lstat(name, dir_fd=source)
        if stat.S_ISLNK(status.st_mode):
            os.symlink(os.readlink(name, dir_fd=source), name, dir_fd=target)
        elif stat.S_ISDIR(status.st_mode) and depth < _MAX_DEPTH:
            _copy_directory(source, target, name, depth, tally)
        elif stat.S_ISREG(status.st_mode):
            _copy_file(source, target, name, tally)
        else:
            tally.left_out += 1
    except FileNotFoundError:
        pass  # deleted since it was listed
    except OSError as error:
        if error.errno in _DISK_FAULTS:
            raise
        tally.left_out += 1


def _copy_directory(source: int, target: int, name: str, depth: int, tally: Tally) -> None:
    with _opened(name, _OPEN_DIR, source) as original:
        os.mkdir(name, 0o700, dir_fd=target)
        with _opened(name, _OPEN_DIR, target) as copy:
            for child in os.listdir(original):
                _copy_entry(original, copy, child, depth + 1, tally)
            # The workspace itself stays 0700. A command can take the server's own right to
            # write to it away, and then a restore could not move it into place.
            if depth > 0:
                os.fchmod(copy, os.fstat(original).st_mode & 0o777)


def _copy_file(source: int, target: int, name: str, tally: Tally) -> None:
    with _opened(name, _OPEN_FILE, source) as original:
        status = os.fstat(original)
        if not stat.S_ISREG(status.st_mode):  # swapped since it was looked at
            tally.left_out += 1
            return
        with _opened(name, _CREATE_FILE, target) as copy:
            try:
                _copy_data(original, copy, status.st_size)
            except OSError:
                os.unlink(name, dir_fd=target)
                raise
            os.fchmod(copy, status.st_mode & 0o777)
            os.utime(copy, ns=(status.st_atime_ns, status.st_mtime_ns))
    tally.files += 1
    tally.size += status.st_size


def _copy_data(source: int, target: int, size: int) -> None:
    """Copy the first `size` bytes, so that a file that keeps growing comes to an end. Holes
    stay holes: a command can make a file of any size out of nothing but a hole, and written
    out it would fill the disk that holds the backup."""
    os.ftruncate(target, size)
    position = 0
    while position < size:
        try:
            position = os.lseek(source, position, os.SEEK_DATA)
        except OSError as error:
            if error.errno == errno.ENXIO:  # nothing but a hole is left
                return
            raise
        end = min(os.lseek(source, position, os.SEEK_HOLE), size)
        while position < end:
            chunk = os.pread(source, min(_CHUNK, end - position), position)
            if not chunk:  # cut short meanwhile
                return
            position += os.pwrite(target, chunk, position)


@contextlib.contextmanager
def _opened(path: str | Path, flags: int, directory: int | None = None) -> Iterator[int]:
    descriptor = os.open(path, flags, 0o600, dir_fd=directory)
    try:
        yield descriptor
    finally:
        os.close(descriptor)
