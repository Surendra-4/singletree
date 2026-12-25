"""The program that runs next to a workspace: path rules, file operations, command supervision.

Both drivers start it once per operation, the process driver directly and the docker driver
inside the container with `python3 -c <this source>`. So both enforce the same rules, and a
symbolic link is always resolved where the command that planted it ran, never on the host.

It must stay self-contained: standard library only, nothing imported from singletree, and
syntax that Python 3.9 accepts, because it runs on whatever python3 the sandbox image has.

Protocol: one JSON request line on stdin, then `size` raw bytes (a file to write, or a command's
stdin). One JSON reply line on stdout, then raw bytes for `read`. `{"ok": false, "error": ...}`
is a refusal the model can be told about. Stdin reaching end-of-input while a command runs means
the harness gave up on it, and the command is killed.
"""

from __future__ import annotations

import contextlib
import json
import os
import signal
import stat
import subprocess
import sys
import threading
import time
from collections import deque
from collections.abc import Iterator
from typing import IO

MOUNT = "/workspace"  # the absolute name of the workspace root that a path may use
_SKIPPED_DIRS = frozenset({".git", "node_modules"})
_DRAIN_S = 0.5  # wait this long for output still in the pipes after the shell has exited
_LISTING_CHARS = 1_000_000  # path characters one listing may hold, however long the names


class Refused(Exception):
    """The operation was not done, for a reason worth telling the model."""


def normalize(path: str) -> str:
    """Return `path` as a workspace-relative POSIX path, `.` for the root.

    Purely lexical: it refuses NUL bytes, absolute paths outside `/workspace` and `..` steps
    that climb above the root. Symbolic links are dealt with by `resolve`.
    """
    if "\0" in path:
        raise Refused("The path contains a NUL byte. Use a plain path such as src/app.py.")
    inside = path
    if path.startswith("/"):
        if path != MOUNT and not path.startswith(MOUNT + "/"):
            raise Refused(
                f"{path} is outside the workspace. "
                "Use a path relative to the workspace root, such as src/app.py."
            )
        inside = path[len(MOUNT) :]
    parts: list[str] = []
    for part in inside.split("/"):
        if part in ("", "."):
            continue
        if part != "..":
            parts.append(part)
        elif parts:
            parts.pop()
        else:
            raise Refused(f"{path} leaves the workspace. Use a path inside the workspace.")
    return "/".join(parts) or "."


def resolve(root: str, path: str) -> tuple[str, str]:
    """Return the workspace-relative form of `path` and the real file it names.

    Links are resolved first and the result must still be inside the workspace, so a link
    planted by a command cannot make a file operation reach anything else.
    """
    relative = normalize(path)
    real_root = os.path.realpath(root)
    real = os.path.realpath(os.path.join(real_root, relative))
    if real != real_root and not real.startswith(real_root + "/"):
        raise Refused(
            f"{relative} goes through a symbolic link that leaves the workspace. "
            "Use a path that stays inside the workspace."
        )
    return relative, real


@contextlib.contextmanager
def _explained(action: str, relative: str) -> Iterator[None]:
    """Turn an operating system error into a refusal that names the workspace path."""
    try:
        yield
    except FileNotFoundError:
        raise Refused(f"{relative} does not exist.") from None
    except IsADirectoryError:
        raise Refused(f"{relative} is a directory, not a file.") from None
    except (NotADirectoryError, FileExistsError):
        raise Refused(f"A parent of {relative} is a file, not a directory.") from None
    except OSError as error:
        raise Refused(f"Cannot {action} {relative}: {error.strerror}.") from None


def _require_regular(fd: int, relative: str) -> None:
    mode = os.fstat(fd).st_mode
    if stat.S_ISDIR(mode):
        raise Refused(f"{relative} is a directory, not a file.")
    if not stat.S_ISREG(mode):
        raise Refused(f"{relative} is not a regular file.")


def read_file(root: str, path: str, max_bytes: int) -> bytes:
    """Return at most `max_bytes` from the start of a regular file."""
    relative, real = resolve(root, path)
    with _explained("read", relative):
        # O_NONBLOCK: opening a FIFO must fail the regular-file test, not wait for a writer.
        fd = os.open(real, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as source:
            _require_regular(fd, relative)
            return source.read(max_bytes)


def write_file(root: str, path: str, data: bytes) -> None:
    """Create or replace a regular file, creating missing parent directories."""
    relative, real = resolve(root, path)
    with _explained("write", relative):
        os.makedirs(os.path.dirname(real), exist_ok=True)
        flags = os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
        fd = os.open(real, flags, 0o666)
        with os.fdopen(fd, "wb") as target:
            _require_regular(fd, relative)
            target.truncate(0)
            target.write(data)


def _entry(path: str, status: os.stat_result) -> dict[str, object]:
    is_file = stat.S_ISREG(status.st_mode)
    return {
        "path": path,
        "is_dir": stat.S_ISDIR(status.st_mode),
        "size": status.st_size if is_file else 0,
    }


def stat_entry(root: str, path: str) -> dict[str, object] | None:
    """Describe what `path` names, following links that stay inside. None when nothing is there."""
    relative, real = resolve(root, path)
    with _explained("inspect", relative):
        try:
            return _entry(relative, os.stat(real))
        except (FileNotFoundError, NotADirectoryError):
            return None


def _children(directory: str) -> list[tuple[str, os.stat_result]]:
    """A directory's entries in name order, not following links.

    Empty when the directory cannot be opened (unreadable, or replaced by something else since
    it was listed), so one bad directory does not fail a whole listing.
    """
    try:
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        return []
    found: list[tuple[str, os.stat_result]] = []
    try:
        with os.scandir(fd) as entries:
            for entry in entries:
                with contextlib.suppress(FileNotFoundError):  # removed while being listed
                    found.append((entry.name, entry.stat(follow_symlinks=False)))
    finally:
        os.close(fd)
    return sorted(found, key=lambda item: item[0])


def printable(name: str) -> str:
    """A file name as valid UTF-8; bytes that are not become U+FFFD."""
    return name.encode("utf-8", "surrogateescape").decode("utf-8", "replace")


def walk(root: str, path: str, max_entries: int) -> list[dict[str, object]]:
    """List what is under a directory, nearest levels first, up to `max_entries`.

    Breadth-first, so a cut-off listing still shows every shallow entry. Links are listed and
    never entered, and neither are `.git` and `node_modules`. The listing also ends once its
    paths add up to a fixed amount of text, so no tree can make the reply unbounded.
    """
    relative, real = resolve(root, path)
    with _explained("list", relative):
        if not stat.S_ISDIR(os.stat(real).st_mode):
            raise Refused(f"{relative} is a file, not a directory.")
    entries: list[dict[str, object]] = []
    room = _LISTING_CHARS
    pending = deque([("" if relative == "." else relative + "/", real)])
    while pending and len(entries) < max_entries and room > 0:
        prefix, directory = pending.popleft()
        for name, status in _children(directory):
            if len(entries) == max_entries or room <= 0:
                break
            shown = prefix + printable(name)
            room -= len(shown)
            entries.append(_entry(shown, status))
            if stat.S_ISDIR(status.st_mode) and name not in _SKIPPED_DIRS:
                pending.append((shown + "/", os.path.join(directory, name)))
    return entries


class _Capture(threading.Thread):
    """Drains one output pipe, keeping its first and last bytes within a fixed budget."""

    def __init__(self, pipe: IO[bytes], budget: int) -> None:
        super().__init__(daemon=True)
        self._fd = pipe.fileno()
        self._head_room = budget // 2
        self._tail_room = budget - self._head_room
        self._head = bytearray()
        self._tail = bytearray()
        self.dropped = 0
        self.start()

    def run(self) -> None:
        while True:
            chunk = os.read(self._fd, 65536)
            if not chunk:
                return
            taken = self._head_room - len(self._head)
            self._head += chunk[:taken]
            self._tail += chunk[taken:]
            excess = len(self._tail) - self._tail_room
            if excess > 0:
                del self._tail[:excess]
                self.dropped += excess

    def text(self) -> str:
        gap = f"\n[... {self.dropped} bytes dropped ...]\n" if self.dropped else ""
        return self._head.decode("utf-8", "replace") + gap + self._tail.decode("utf-8", "replace")


def _kill_group(group: int) -> None:
    with contextlib.suppress(ProcessLookupError):  # every member has already exited
        os.killpg(group, signal.SIGKILL)


def _feed(pipe: IO[bytes], data: bytes) -> None:
    with contextlib.suppress(BrokenPipeError), pipe:  # the command may exit without reading
        pipe.write(data)


def _kill_group_when_abandoned(group: int) -> None:
    while os.read(0, 4096):
        pass
    _kill_group(group)
    os._exit(1)


def run_command(
    root: str,
    command: str,
    cwd: str,
    timeout_s: float,
    stdin: bytes | None,
    max_output: int,
    reap: bool,
) -> dict[str, object]:
    """Run a shell command in its own process group and report how it ended.

    The group is killed on timeout and when the harness goes away. With `reap` it is also
    killed once the shell exits, for a driver that has no container to end stray processes.
    """
    relative, directory = resolve(root, cwd)
    if not os.path.isdir(directory):
        raise Refused(f"{relative} is not a directory, so a command cannot run there.")
    started = time.monotonic()
    with _explained("run a command in", relative):
        process = subprocess.Popen(
            ["/bin/sh", "-c", command],
            cwd=directory,
            stdin=subprocess.DEVNULL if stdin is None else subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
    assert process.stdout is not None
    assert process.stderr is not None
    captures = (_Capture(process.stdout, max_output), _Capture(process.stderr, max_output))
    if stdin is not None:
        assert process.stdin is not None
        threading.Thread(target=_feed, args=(process.stdin, stdin), daemon=True).start()
    threading.Thread(target=_kill_group_when_abandoned, args=(process.pid,), daemon=True).start()
    timed_out = False
    try:
        process.wait(timeout_s)
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_group(process.pid)
        process.wait()
    if reap:
        _kill_group(process.pid)
    for capture in captures:
        capture.join(_DRAIN_S)  # a background process may hold the pipe open for ever
    exited = not timed_out and process.returncode >= 0
    return {
        "ok": True,
        "exit_code": process.returncode if exited else None,
        "timed_out": timed_out,
        "truncated": any(capture.dropped for capture in captures),
        "duration_ms": round((time.monotonic() - started) * 1000, 1),
        "stdout": captures[0].text(),
        "stderr": captures[1].text(),
    }


def _text(request: dict[str, object], key: str) -> str:
    value = request[key]
    if not isinstance(value, str):
        raise TypeError(f"{key} must be a string")
    return value


def _number(request: dict[str, object], key: str) -> float:
    value = request[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{key} must be a number")
    return value


def _serve(
    root: str, request: dict[str, object], payload: bytes
) -> tuple[dict[str, object], bytes]:
    op = _text(request, "op")
    if op == "exec":
        return run_command(
            root,
            _text(request, "command"),
            cwd=_text(request, "cwd"),
            timeout_s=_number(request, "timeout_s"),
            stdin=payload if request["has_stdin"] else None,
            max_output=int(_number(request, "max_output")),
            reap=bool(request["reap"]),
        ), b""
    path = _text(request, "path")
    if op == "read":
        return {"ok": True}, read_file(root, path, int(_number(request, "max_bytes")))
    if op == "write":
        write_file(root, path, payload)
        return {"ok": True}, b""
    if op == "stat":
        return {"ok": True, "entry": stat_entry(root, path)}, b""
    if op == "walk":
        return {"ok": True, "entries": walk(root, path, int(_number(request, "max_entries")))}, b""
    raise ValueError(f"unknown operation {op}")


def _receive() -> tuple[dict[str, object], bytes]:
    """Read the request line and its payload from the raw descriptor.

    Unbuffered on purpose: the abandonment watcher reads the same descriptor afterwards, and a
    thread blocked inside a buffered reader can crash the interpreter at exit.
    """
    received = bytearray()
    while b"\n" not in received:
        chunk = os.read(0, 65536)
        if not chunk:
            raise EOFError("stdin closed before the request line ended")
        received += chunk
    line, _, payload = bytes(received).partition(b"\n")
    request = json.loads(line)
    if not isinstance(request, dict):
        raise TypeError("the request must be a JSON object")
    size = int(_number(request, "size"))
    while len(payload) < size:
        chunk = os.read(0, 65536)
        if not chunk:
            raise EOFError("stdin closed before the payload ended")
        payload += chunk
    return request, payload[:size]


def _send(data: bytes) -> None:
    view = memoryview(data)
    while view:
        view = view[os.write(1, view) :]


def main() -> None:
    request, payload = _receive()
    try:
        reply, body = _serve(sys.argv[1], request, payload)
    except Refused as refusal:
        reply, body = {"ok": False, "error": str(refusal)}, b""
    _send(json.dumps(reply).encode() + b"\n" + body)


if __name__ == "__main__":
    main()
