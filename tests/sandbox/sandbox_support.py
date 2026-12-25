"""Helpers shared by the sandbox tests."""

from __future__ import annotations

import asyncio
import os
import subprocess
import time
from collections.abc import Callable
from pathlib import Path


async def eventually(check: Callable[[], bool], timeout_s: float = 20.0) -> None:
    """Wait, in small steps, until `check` holds."""
    deadline = time.monotonic() + timeout_s
    while not check():
        assert time.monotonic() < deadline, "the condition never became true"
        await asyncio.sleep(0.01)


def process_alive(pid: int) -> bool:
    """Whether a process is still running. A zombie waiting to be reaped is not."""
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except FileNotFoundError:
        return False


class FakeClock:
    def __init__(self) -> None:
        self.now = time.time()

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def docker(*args: str) -> str:
    """Run a docker command the way an operator would, and return what it printed."""
    done = subprocess.run(["docker", *args], capture_output=True, text=True, check=False)
    return done.stdout.strip()


def remove_containers(root: Path) -> None:
    """Remove every container the tests created for this root, whatever state a test left."""
    names = docker("ps", "--all", "--quiet", "--filter", f"label=singletree.root={root.resolve()}")
    if names:
        docker("rm", "--force", *names.split())


def write_latin1_named_file(directory: Path, text: str) -> None:
    """Create `café.txt` with the name in Latin-1, which is not valid UTF-8."""
    with open(os.fsencode(directory) + b"/caf\xe9.txt", "w") as file:
        file.write(text)
