"""Content-addressed snapshots of one session's workspace.

A snapshot is a manifest (path to file blob and mode, symbolic link target, or directory mode)
plus the file contents as blobs named by their SHA-256. The store lives outside the workspace,
so no command can touch it.

The workspace is read from the host while commands may still be running in it, so it is hostile
input. The walk goes from directory descriptor to directory descriptor and opens nothing through
a link: whatever a command swaps in underneath, a snapshot never holds a byte from outside the
workspace.
"""

from __future__ import annotations

import contextlib
import dataclasses
import errno
import hashlib
import json
import logging
import os
import re
import shutil
import stat
import tempfile
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, NamedTuple

from singletree.protocols import FileChange, NotFound, SandboxError
from singletree.sandbox.guest import Refused, normalize, printable

logger = logging.getLogger(__name__)

_ID = re.compile(r"[0-9a-f]{32}")
_MAX_ENTRIES = 100_000  # a workspace with more files and directories is not snapshotted
_MAX_DEPTH = 128  # directories nested deeper are left out
_SETTLED_NS = 2_000_000_000  # a file changed more recently is hashed again next time
_CHUNK = 1024 * 1024
_OPEN_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
# O_NONBLOCK: a file swapped for a FIFO must fail the regular-file test, not wait for a writer.
_OPEN_FILE = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK


@dataclass(frozen=True, slots=True)
class _Node:
    kind: Literal["file", "symlink", "dir"]
    mode: int = 0  # permission bits of a file or directory
    blob: str = ""  # SHA-256 of a file's content
    target: str = ""  # where a symbolic link points


class _Seen(NamedTuple):
    """What a file looked like when its blob was stored; equal values mean it is unchanged."""

    size: int
    mtime_ns: int
    ctime_ns: int  # unlike mtime, a command cannot set this back
    blob: str


class _OverLimit(Exception):
    """The workspace is larger than a snapshot may be."""


class _LeftOut(Exception):
    """One entry cannot be captured; the rest of the workspace still can."""


@contextlib.contextmanager
def _reading() -> Iterator[None]:
    """Mark an error from reading the workspace: it costs one entry, not the snapshot."""
    try:
        yield
    except OSError as error:
        raise _LeftOut from error


@dataclass(slots=True)
class _Scan:
    seen_before: dict[str, _Seen]
    budget: int
    nodes: dict[str, _Node] = field(default_factory=dict)
    seen: dict[str, _Seen] = field(default_factory=dict)
    hashed: int = 0
    left_out: int = 0


class SnapshotStore:
    """The snapshots of one session, kept in `directory`. Every method blocks: call off-loop."""

    def __init__(
        self, directory: Path, max_bytes: int, *, now_ns: Callable[[], int] = time.time_ns
    ) -> None:
        self._directory = directory
        self._blobs = directory / "blobs"
        self._manifests = directory / "manifests"
        self._index = directory / "index.json"
        self._max_bytes = max_bytes
        self._now_ns = now_ns

    def take(self, workspace: Path) -> str | None:
        """Record the workspace and return the snapshot id, which is a hash of its manifest.

        Returns None when the files add up to more than the size limit. A file whose size and
        times equal those of the previous snapshot is not read again. Entries that cannot be
        captured (special files, anything unreadable, directories nested too deep) are left
        out and counted in the log.
        """
        started = time.monotonic()
        self._blobs.mkdir(parents=True, exist_ok=True)
        self._manifests.mkdir(exist_ok=True)
        scan = _Scan(seen_before=self._read_index(), budget=self._max_bytes)
        root = os.open(workspace, _OPEN_DIR)
        try:
            self._scan(root, "", 1, scan)
        except _OverLimit:
            # From here on a fork or rewind of this session finds no workspace to restore.
            logger.warning(
                "workspace over the snapshot limit, not recorded",
                extra={
                    "workspace": workspace.name,
                    "bytes_read": self._max_bytes - scan.budget,
                    "max_bytes": self._max_bytes,
                    "entries_seen": len(scan.nodes),
                    "max_entries": _MAX_ENTRIES,
                },
            )
            return None
        finally:
            os.close(root)
        manifest = json.dumps(
            {path: dataclasses.asdict(node) for path, node in scan.nodes.items()},
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
        snapshot_id = hashlib.sha256(manifest).hexdigest()[:32]
        self._write(self._manifests / f"{snapshot_id}.json", manifest)
        self._write(self._index, json.dumps(scan.seen).encode())
        logger.log(
            logging.WARNING if scan.left_out else logging.DEBUG,
            "workspace snapshot taken",
            extra={
                "snapshot_id": snapshot_id,
                "entries": len(scan.nodes),
                "hashed": scan.hashed,
                "left_out": scan.left_out,
                "ms": round((time.monotonic() - started) * 1000, 1),
            },
        )
        return snapshot_id

    def diff(self, older: str | None, newer: str) -> list[FileChange]:
        """Files and links that differ between two snapshots, by path. None is the empty one."""
        before = _leaves(self._nodes(older)) if older is not None else {}
        after = _leaves(self._nodes(newer))
        changes: list[FileChange] = []
        for path in sorted(before.keys() | after.keys()):
            if before.get(path) == after.get(path):
                continue
            change: Literal["added", "modified", "deleted"] = (
                "added" if path not in before else "deleted" if path not in after else "modified"
            )
            changes.append(FileChange(path=printable(path), change=change))
        return changes

    def read(self, snapshot_id: str, path: str, max_bytes: int | None = None) -> bytes:
        """The content a file had in a snapshot, or only its first `max_bytes` bytes."""
        try:
            relative = normalize(path)
        except Refused as refusal:
            raise SandboxError(str(refusal)) from None
        node = self._nodes(snapshot_id).get(relative)
        if node is None:
            raise NotFound(f"{relative} is not in snapshot {snapshot_id}")
        if node.kind != "file":
            what = "a directory" if node.kind == "dir" else "a symbolic link"
            raise SandboxError(f"{relative} is {what} in this snapshot, not a file.")
        with (self._blobs / node.blob).open("rb") as blob:
            return blob.read(-1 if max_bytes is None else max_bytes)

    def restore(self, snapshot_id: str | None, workspace: Path, heir: SnapshotStore) -> None:
        """Create `workspace` with a snapshot's files (empty for None) and give `heir` the history.

        The files are copied, never linked, so the new workspace cannot change a blob. The
        workspace appears in one rename, complete or not at all. `heir` gets every manifest and
        blob of this store as hard links, so snapshot ids in a forked log still resolve.
        """
        nodes = sorted(self._nodes(snapshot_id).items()) if snapshot_id is not None else []
        workspace.parent.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=".restore-", dir=workspace.parent))
        try:
            for path, node in nodes:  # sorted: a directory comes before what it contains
                target = staging / path
                if node.kind == "dir":
                    target.mkdir(mode=0o700)
                elif node.kind == "symlink":
                    os.symlink(node.target, target)
                else:
                    shutil.copyfile(self._blobs / node.blob, target)
                    target.chmod(node.mode)
            for path, node in reversed(nodes):  # modes last: a directory may be read-only
                if node.kind == "dir":
                    (staging / path).chmod(node.mode)
            try:
                os.rename(staging, workspace)
            except OSError as error:
                if error.errno in (errno.ENOTEMPTY, errno.EEXIST):
                    raise SandboxError(f"{workspace.name} already has a workspace.") from None
                raise
        except BaseException:
            remove_tree(staging)
            raise
        for shared in (self._manifests, self._blobs):
            if not shared.is_dir():
                continue  # this store has never taken a snapshot
            inherited = heir._directory / shared.name
            inherited.mkdir(parents=True, exist_ok=True)
            for item in shared.iterdir():
                with contextlib.suppress(FileExistsError):
                    os.link(item, inherited / item.name)

    def _scan(self, fd: int, prefix: str, depth: int, scan: _Scan) -> None:
        with os.scandir(fd) as found:
            names = sorted(entry.name for entry in found)
        for name in names:
            if len(scan.nodes) == _MAX_ENTRIES:
                raise _OverLimit
            try:
                self._record(fd, name, prefix + name, depth, scan)
            except _LeftOut:
                scan.left_out += 1

    def _record(self, fd: int, name: str, path: str, depth: int, scan: _Scan) -> None:
        with _reading():
            status = os.lstat(name, dir_fd=fd)
        mode = status.st_mode & 0o777
        if stat.S_ISLNK(status.st_mode):
            with _reading():
                scan.nodes[path] = _Node("symlink", target=os.readlink(name, dir_fd=fd))
        elif stat.S_ISDIR(status.st_mode) and depth < _MAX_DEPTH:
            with _reading():
                child = os.open(name, _OPEN_DIR, dir_fd=fd)
            try:
                scan.nodes[path] = _Node("dir", mode=mode)
                self._scan(child, path + "/", depth + 1, scan)
            finally:
                os.close(child)
        elif stat.S_ISREG(status.st_mode):
            scan.nodes[path] = _Node(
                "file", mode=mode, blob=self._blob_of(fd, name, path, status, scan)
            )
        else:
            raise _LeftOut

    def _blob_of(self, fd: int, name: str, path: str, status: os.stat_result, scan: _Scan) -> str:
        """The blob holding this file's content, storing it unless the file is unchanged."""
        if status.st_size > scan.budget:
            raise _OverLimit
        seen = scan.seen_before.get(path)
        look = (status.st_size, status.st_mtime_ns, status.st_ctime_ns)
        if seen is not None and seen[:3] == look and (self._blobs / seen.blob).is_file():
            scan.budget -= status.st_size
            scan.seen[path] = seen
            return seen.blob
        with _reading():
            source = os.fdopen(os.open(name, _OPEN_FILE, dir_fd=fd), "rb")
        digest = hashlib.sha256()
        with (
            source,
            tempfile.NamedTemporaryFile(dir=self._directory, prefix="incoming-") as incoming,
        ):
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                raise _LeftOut
            while True:
                with _reading():
                    chunk = source.read(_CHUNK)
                if not chunk:
                    break
                scan.budget -= len(chunk)  # counted as read, in case the file is still growing
                if scan.budget < 0:
                    raise _OverLimit
                digest.update(chunk)
                incoming.write(chunk)
            incoming.flush()
            blob = digest.hexdigest()
            # Linking, not renaming: an existing blob stays as it is, and the temporary file
            # still deletes itself whatever happens.
            with contextlib.suppress(FileExistsError):
                os.link(incoming.name, self._blobs / blob)
        scan.hashed += 1
        if self._now_ns() - status.st_ctime_ns > _SETTLED_NS:
            # Timestamps are coarse: a file changed again in the same tick would look unchanged,
            # so only a file that has been still for a while is remembered.
            scan.seen[path] = _Seen(*look, blob)
        return blob

    def _nodes(self, snapshot_id: str) -> dict[str, _Node]:
        if not _ID.fullmatch(snapshot_id):
            raise NotFound(f"no snapshot {snapshot_id!r}")
        try:
            rows = json.loads((self._manifests / f"{snapshot_id}.json").read_bytes())
        except FileNotFoundError:
            raise NotFound(f"no snapshot {snapshot_id}") from None
        return {path: _Node(**row) for path, row in rows.items()}

    def _read_index(self) -> dict[str, _Seen]:
        """What the previous snapshot saw. It is only a cache: when unusable, start afresh."""
        try:
            rows = json.loads(self._index.read_bytes())
            return {path: _Seen(*row) for path, row in rows.items()}
        except FileNotFoundError:
            return {}
        except (ValueError, TypeError, AttributeError):
            logger.warning("snapshot index unreadable, hashing every file again", exc_info=True)
            return {}

    def _write(self, path: Path, data: bytes) -> None:
        with tempfile.NamedTemporaryFile(
            dir=self._directory, prefix="incoming-", delete=False
        ) as incoming:
            incoming.write(data)
        os.replace(incoming.name, path)


def _leaves(nodes: dict[str, _Node]) -> dict[str, _Node]:
    return {path: node for path, node in nodes.items() if node.kind != "dir"}


def remove_tree(path: Path) -> None:
    """Delete a directory tree, including directories a command left without permissions."""
    if not path.is_dir() or path.is_symlink():
        path.unlink(missing_ok=True)
        return
    pending = [path]
    while pending:
        directory = pending.pop()
        directory.chmod(0o700)
        with os.scandir(directory) as found:
            pending.extend(Path(e.path) for e in found if e.is_dir(follow_symlinks=False))
    shutil.rmtree(path)
