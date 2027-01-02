"""LRAB, the benchmark of Mingbird's authors, run as they run it. README.md ("Outside task
sets") says where the arena still differs from their runs.

Their files are fetched at run time from the pinned commit of their repository and never kept
in this one: their code is Apache-2.0, their tasks and fixtures CC BY 4.0. What follows their
`bench/lrab/runners/run_bench.py`, `bench/lrab/scoring/score_task.py` and their protocol as
`benchmarks/README.md` states it:

- `lrab` is their 18 tasks (`bench/lrab/tasks`), the ones their published numbers are on;
  `lrab-heldout` is their 18 held-out tasks (`bench/lrab/tasks_heldout`), made later from the
  same fixtures as tasks "that never appeared during development".
- The prompt is the task's `prompt`, word for word. The workspace is what their runner's
  `prepare_workdir` makes: each fixture at the top under its own name, and the prompt in
  `task_input.txt`.
- The clock is their protocol's, 90 minutes and 180 for the fourth tier, over the 60 and 90
  the task files still carry. A task that names `kill_at_pct` is killed at that share of it
  and its command started again for the rest, as their runner does.
- The score is their scorer's `total`, deterministic only (`--no-judge`: their runner's default,
  and their design says no judge is anywhere in the pipeline), and 0 when the clock ran out.
  Their benchmark has no pass mark: the arena counts full marks as a pass.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from .core import WORK, Scorer, Task

REPOSITORY = "https://github.com/Mingbird/Mingbird-agent.git"
TAG = "v3.4.2"
COMMIT = "890897e89f3c4f04211f9ba498f56d765f8e67cf"  # the tag's
SETS = {"lrab": "tasks", "lrab-heldout": "tasks_heldout"}  # suite -> folder under bench/lrab
MOUNT = "/lrab"  # bench/lrab in the grader's container, read-only
PROMPT_FILE = "task_input.txt"  # where their runner writes the prompt, in the workspace
MINUTES, LONG_MINUTES, LONG_TIER = 90, 180, "tier4_longhorizon"
# Their runner sets 32768 for Mingbird and agent-mini "to align with the other agents".
CONTEXT_WINDOW = 32768
# Of their requirements.txt, what a task's commands can use: numpy, and Pillow, which their
# scorer itself needs to check an image. The rest is their desktop app's.
PACKAGES = ("python3-numpy", "python3-pil")
PARTS = ("milestone_score", "final_score", "total")  # what the attempt records of the score


def fetch(cache: Path) -> Path:
    """Clone their repository at TAG into `cache`, check that it is COMMIT, and return its
    bench/lrab. Cloned anew every time: a folder that nothing checked is never used."""
    target = cache / f"mingbird-{COMMIT}"
    shutil.rmtree(target, ignore_errors=True)
    cache.mkdir(parents=True, exist_ok=True)
    clone = ["git", "clone", "--quiet", "--depth", "1", "--branch", TAG, REPOSITORY, str(target)]
    done = subprocess.run(clone, capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise ValueError(f"could not clone {REPOSITORY} at {TAG}: {done.stderr.strip()[-500:]}")
    head = subprocess.run(
        ["git", "-C", str(target), "rev-parse", "HEAD"], capture_output=True, text=True, check=False
    ).stdout.strip()
    if head != COMMIT:
        raise ValueError(f"{REPOSITORY} at {TAG} is {head}, not {COMMIT}")
    return target / "bench" / "lrab"


def _specs(root: Path, suite: str) -> dict[str, Path]:
    """The task files of a set, by id: one JSON file per task in a folder per tier."""
    return {path.stem: path for path in sorted((root / SETS[suite]).glob("*/*.json"))}


def load_tasks(root: Path, suite: str, ids: Sequence[str]) -> list[Task]:
    specs = _specs(root, suite)
    wanted = sorted(specs) if list(ids) == ["all"] else ids
    unknown = [task_id for task_id in wanted if task_id not in specs]
    if unknown:
        raise ValueError(f"no such task in {suite}: {', '.join(unknown)}")
    return [load_task(root, suite, specs[task_id]) for task_id in wanted]


def load_task(root: Path, suite: str, path: Path) -> Task:
    spec = json.loads(path.read_text("utf-8"))
    if spec["id"] != path.stem:
        raise ValueError(f"{path} names itself {spec['id']}")
    clock_s = (LONG_MINUTES if path.parent.name == LONG_TIER else MINUTES) * 60
    argv = (
        "python3",
        f"{MOUNT}/scoring/score_task.py",
        "--task",
        f"{MOUNT}/{path.relative_to(root).as_posix()}",
        "--workdir",
        WORK,
        "--no-judge",
    )
    return Task(
        id=path.stem,
        category=path.parent.name,  # the tier
        prompt=spec["prompt"],
        budget={"max_seconds": clock_s},
        checks=(),
        root=path.parent,
        workspace=workspace(root, spec),
        grading={},
        suite=suite,
        clock_s=clock_s,
        kill_at_pct=spec.get("kill_at_pct"),
        scorer=Scorer(
            root=root,
            mount=MOUNT,
            argv=argv,
            read=read_score,
            source=f"{REPOSITORY} {TAG} {COMMIT} bench/lrab/{SETS[suite]}",
            packages=PACKAGES,
        ),
    )


def workspace(root: Path, spec: dict[str, Any]) -> dict[str, bytes]:
    """What their runner's prepare_workdir puts in a fresh workdir: a fixture file at the top
    under its own name, a fixture folder under its own name, the prompt in task_input.txt. A
    fixture that is neither is skipped, as there."""
    files: dict[str, bytes] = {}
    for relative in spec.get("fixtures") or []:
        source = root / relative
        if source.is_file():
            files[source.name] = source.read_bytes()
        elif source.is_dir():
            for path in sorted(source.rglob("*")):
                if path.is_file():
                    files[f"{source.name}/{path.relative_to(source).as_posix()}"] = (
                        path.read_bytes()
                    )
    files[PROMPT_FILE] = spec["prompt"].encode("utf-8")
    return files


def read_score(printed: str) -> tuple[float, dict[str, object]]:
    """Their scorer prints one JSON object; `total` is the task's score."""
    try:
        found = json.loads(printed)
        return float(found["total"]), {key: found.get(key) for key in PARTS}
    except (ValueError, KeyError, TypeError) as error:
        raise ValueError(f"not their scorer's JSON: {error}") from error
