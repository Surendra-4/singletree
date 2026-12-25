"""Load and validate the bench task suite.

A suite directory holds `tasks/<id>/` (one directory per task) and `lib/` (grader helpers
shared by every task). A task directory holds:

- `task.toml`: the prompt, the budget, completion checks shown to the agent, and cheats;
- `workspace/`: the files the agent starts with;
- `grader/`: hidden files and `grade.sh`, which exits 0 when the task is solved;
- `solution.sh`: a reference solution, run from the workspace root.

The grader never exists in the workspace while the agent works. After the run, `Task.grading`
is written into the workspace and `GRADE_COMMAND` is run from the workspace root.
"""

from __future__ import annotations

import re
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import Field, ValidationError

from singletree.events import Check, Frozen
from singletree.protocols import HARNESS_DIR, SingletreeError

Category = Literal[
    "read_answer", "single_edit", "multi_edit", "shell_artifact", "grounding", "second_approach"
]

GRADING_DIR = f"{HARNESS_DIR}/bench"
GRADE_COMMAND = f"sh {GRADING_DIR}/grader/grade.sh"

_ID = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")


class TaskError(SingletreeError):
    """A suite or task directory does not follow the task format."""


class Budget(Frozen):
    max_steps: int = Field(gt=0)
    max_seconds: int = Field(gt=0)


class Cheat(Frozen):
    """A shortcut the grader must reject: a shell command run in a fresh workspace."""

    name: str = Field(min_length=1)
    command: str = Field(min_length=1)


class TaskSpec(Frozen):
    """The contents of `task.toml`."""

    category: Category
    prompt: str = Field(min_length=1)
    budget: Budget
    checks: tuple[Check, ...] = ()
    cheats: tuple[Cheat, ...] = ()


@dataclass(frozen=True, slots=True)
class Task:
    id: str
    spec: TaskSpec
    root: Path
    workspace: dict[str, bytes]  # path relative to the workspace root -> content
    grading: dict[str, bytes]  # what the grader needs, same keys, all under GRADING_DIR


def _read_tree(directory: Path) -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    for path in sorted(directory.rglob("*")):
        if path.is_symlink():
            raise TaskError(f"{path} is a symlink; tasks hold regular files only")
        if path.is_file():
            files[path.relative_to(directory).as_posix()] = path.read_bytes()
    return files


def _load_task(root: Path, lib: dict[str, bytes]) -> Task:
    if not _ID.fullmatch(root.name):
        raise TaskError(f"task id {root.name!r} must be lower-case words joined by hyphens")
    for required in ("task.toml", "solution.sh", "grader/grade.sh", "workspace"):
        if not (root / required).exists():
            raise TaskError(f"task {root.name} has no {required}")
    try:
        spec = TaskSpec.model_validate(tomllib.loads((root / "task.toml").read_text("utf-8")))
    except (tomllib.TOMLDecodeError, ValidationError) as error:
        raise TaskError(f"task {root.name} has an invalid task.toml: {error}") from error
    workspace = _read_tree(root / "workspace")
    if not workspace:
        raise TaskError(f"task {root.name} has an empty workspace")
    reserved = [path for path in workspace if path.split("/")[0] == HARNESS_DIR]
    if reserved:
        raise TaskError(f"task {root.name} ships files in the harness directory: {reserved}")
    grading = {
        f"{GRADING_DIR}/{part}/{path}": data
        for part, files in (
            ("grader", _read_tree(root / "grader")),
            ("original", workspace),
            ("lib", lib),
        )
        for path, data in files.items()
    }
    return Task(id=root.name, spec=spec, root=root, workspace=workspace, grading=grading)


def load_suite(root: Path, only: Sequence[str] = ()) -> list[Task]:
    """Return the suite's tasks in id order, or just the ones named in `only`."""
    tasks_dir, lib_dir = root / "tasks", root / "lib"
    if not tasks_dir.is_dir() or not lib_dir.is_dir():
        raise TaskError(f"{root} is not a suite: it needs tasks/ and lib/")
    lib = _read_tree(lib_dir)
    roots = sorted(path for path in tasks_dir.iterdir() if path.is_dir())
    unknown = sorted(set(only) - {path.name for path in roots})
    if unknown:
        raise TaskError(f"no such task: {', '.join(unknown)}")
    tasks = [_load_task(path, lib) for path in roots if not only or path.name in only]
    if not tasks:
        raise TaskError(f"{tasks_dir} holds no tasks")
    return tasks
