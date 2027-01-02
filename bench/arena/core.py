"""Tasks, the prompt every harness is given, and what an adapter is.

The task format is Singletree's (`src/singletree/bench/tasks.py`). It is read again here, without
the package, so that the arena needs nothing but the standard library; a test keeps the two
readings equal.
"""

from __future__ import annotations

import tomllib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

HARNESS_DIR = ".singletree"
GRADING_DIR = f"{HARNESS_DIR}/bench"
GRADE_COMMAND = f"sh {GRADING_DIR}/grader/grade.sh"
CHECKS = ("none", "prompt", "native")  # the values of `--checks`
THINKING = ("server-default", "off")  # the values of `--thinking`
SAMPLING = ("shipped", "equal")  # the values of `--sampling`
HOME = "/home/arena"  # the harness's home in its container, where `Attempt.home` is mounted
WORK = "/workspace"  # the harness's working directory: its workspace, or empty if it makes its own


@dataclass(frozen=True)
class Check:
    name: str
    command: str
    timeout_s: float = 120.0


@dataclass(frozen=True)
class Scorer:
    """A task set's own scorer, run unmodified in the grader's container once the harness's is
    gone: `argv`, from the graded copy at WORK, with `root` (the set's files on this machine)
    mounted read-only at `mount`. `read` turns what it printed into a score from 0 to 1, where 1
    is every check met, and the parts of it to record; it raises ValueError when it cannot."""

    root: Path
    mount: str
    argv: tuple[str, ...]
    read: Callable[[str], tuple[float, dict[str, object]]]
    source: str  # where the set's files came from, for run.json
    packages: tuple[str, ...] = ()  # Debian packages arena-base needs for the set's tasks


@dataclass(frozen=True)
class Task:
    id: str
    category: str
    prompt: str
    budget: dict[str, int]  # the task's own `[budget]`: max_steps and max_seconds
    checks: tuple[Check, ...]
    root: Path
    workspace: dict[str, bytes]  # path relative to the workspace root -> content
    grading: dict[str, bytes]  # what the grader needs, keyed as Singletree keys it: GRADING_DIR/...
    # The rest is for a task set from outside (lrab.py), which keeps its own rules.
    suite: str = "bench"
    clock_s: int | None = None  # the set's wall clock for the task; None: the run's `--budget`
    kill_at_pct: int | None = None  # kill at this share of the clock and start it again
    scorer: Scorer | None = None  # None: the grader in `grading`


def _read_tree(directory: Path) -> dict[str, bytes]:
    return {
        path.relative_to(directory).as_posix(): path.read_bytes()
        for path in sorted(directory.rglob("*"))
        if path.is_file()
    }


def task_ids(suite: Path) -> list[str]:
    return sorted(path.name for path in (suite / "tasks").iterdir() if path.is_dir())


def load_task(suite: Path, task_id: str) -> Task:
    root = suite / "tasks" / task_id
    if not (root / "task.toml").is_file():
        raise ValueError(f"no such task: {task_id}")
    spec = tomllib.loads((root / "task.toml").read_text("utf-8"))
    workspace = _read_tree(root / "workspace")
    parts = (
        ("grader", _read_tree(root / "grader")),
        ("original", workspace),
        ("lib", _read_tree(suite / "lib")),
    )
    return Task(
        id=task_id,
        category=spec["category"],
        prompt=spec["prompt"],
        budget=dict(spec["budget"]),
        checks=tuple(Check(**check) for check in spec.get("checks", ())),
        root=root,
        workspace=workspace,
        grading={
            f"{GRADING_DIR}/{part}/{path}": data
            for part, files in parts
            for path, data in files.items()
        },
    )


def load_tasks(suite: Path, ids: Sequence[str]) -> list[Task]:
    return [load_task(suite, task_id) for task_id in (task_ids(suite) if ids == ["all"] else ids)]


def compose_prompt(task: Task, checks: str) -> str:
    """What every harness is told. With `checks` "prompt" or "native" the task's completion
    checks are named at the end, in the same words for every harness; with "none" no harness
    hears of them. ("native" also gives Singletree the checks to run itself: its adapter.)"""
    if checks == "none" or not task.checks:
        return task.prompt
    commands = "; ".join(f"`{check.command}`" for check in task.checks)
    return f"{task.prompt.rstrip()}\n\nYou can check your work with: {commands}\n"


@dataclass(frozen=True)
class Attempt:
    """What an adapter is given to start its harness on one task."""

    task: Task
    repeat: int  # from 1
    checks: str  # one of CHECKS
    prompt: str  # compose_prompt(task, checks): pass it on as it is
    budget_s: int  # the wall clock, enforced from outside; a harness's own caps go above it
    model: str  # the model name requests carry, as the server calls its model
    base_url: str  # the model endpoint as the harness's container reaches it, ending in /v1
    context_window: int  # tokens the server holds per request
    home: Path  # on this machine, mounted at HOME: the harness's configuration goes here


@dataclass(frozen=True)
class Launch:
    """How to start the harness: the command in its container and what it was set to."""

    argv: list[str]
    env: dict[str, str] = field(default_factory=dict)
    settings: dict[str, object] = field(default_factory=dict)  # recorded with the result


def worked_in_place(home: Path, work: Path) -> Path | None:
    """Where the workspace is after the run, for a harness that worked in the one it was given."""
    return work


def no_extras(home: Path) -> dict[str, object]:
    return {}


@dataclass(frozen=True)
class Adapter:
    """One harness. README.md says what each field must do."""

    name: str
    version: str  # the pinned version that the Dockerfile installs
    dockerfile: Path
    launch: Callable[[Attempt], Launch]
    build_args: Mapping[str, str] = field(default_factory=dict)
    build_context: Path | None = None  # None: the directory the Dockerfile is in
    workspace: Callable[[Path, Path], Path | None] = worked_in_place  # (home, work) -> workspace
    extras: Callable[[Path], dict[str, object]] = no_extras  # (home) -> harness's own facts
    # Names the harness writes for itself at the top of the workspace. The graded copy leaves
    # them out, as the suite's grader ignores `.singletree/`; the rig refuses a name any task's
    # files use.
    own_dirs: tuple[str, ...] = ()
    # Suffixes of the backups the harness writes beside files, such as ".bak": the graded copy
    # leaves out `X.bak` anywhere when X is a task file or is there at the end, unless the task
    # itself has a file `X.bak`.
    own_suffixes: tuple[str, ...] = ()
