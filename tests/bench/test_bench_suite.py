"""Every task in the suite is solvable, starts unsolved, and rejects the cheats it names."""

from __future__ import annotations

import os
import subprocess
from collections import Counter
from pathlib import Path

import pytest

from singletree.bench.tasks import GRADE_COMMAND, Cheat, Task, load_suite

SUITE_DIR = Path(__file__).resolve().parents[2] / "bench"
SUITE = load_suite(SUITE_DIR)
CHEATS = [(task, cheat) for task in SUITE for cheat in task.spec.cheats]
TIMEOUT_S = 120

by_task = pytest.mark.parametrize("task", SUITE, ids=lambda task: task.id)


def write_files(root: Path, files: dict[str, bytes]) -> None:
    for relative, data in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def shell(command: str, workspace: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["sh", "-c", command],
        cwd=workspace,
        env={"PATH": os.environ["PATH"], "HOME": str(workspace.parent)},
        capture_output=True,
        text=True,
        timeout=TIMEOUT_S,
    )


def fresh_workspace(task: Task, tmp_path: Path) -> Path:
    workspace = tmp_path / "workspace"
    write_files(workspace, task.workspace)
    return workspace


def grade(task: Task, workspace: Path) -> subprocess.CompletedProcess[str]:
    """Grade the way the runner does: grader files go in after the work, then one command."""
    write_files(workspace, task.grading)
    return shell(GRADE_COMMAND, workspace)


def solve(task: Task, workspace: Path) -> None:
    solved = shell(f'sh "{task.root / "solution.sh"}"', workspace)
    assert solved.returncode == 0, solved.stdout + solved.stderr


@by_task
def test_reference_solution_passes(task: Task, tmp_path: Path) -> None:
    workspace = fresh_workspace(task, tmp_path)
    solve(task, workspace)
    graded = grade(task, workspace)
    assert graded.returncode == 0, graded.stdout + graded.stderr


@by_task
def test_untouched_workspace_fails(task: Task, tmp_path: Path) -> None:
    graded = grade(task, fresh_workspace(task, tmp_path))
    assert graded.returncode != 0


@pytest.mark.parametrize(
    ("task", "cheat"), CHEATS, ids=[f"{task.id}:{cheat.name}" for task, cheat in CHEATS]
)
def test_cheat_fails(task: Task, cheat: Cheat, tmp_path: Path) -> None:
    workspace = fresh_workspace(task, tmp_path)
    cheated = shell(cheat.command, workspace)
    assert cheated.returncode == 0, f"the cheat itself broke: {cheated.stdout}{cheated.stderr}"
    graded = grade(task, workspace)
    assert graded.returncode != 0, f"cheat {cheat.name!r} passed the grader"


@by_task
def test_visible_checks_fail_before_and_pass_after_the_solution(task: Task, tmp_path: Path) -> None:
    if not task.spec.checks:
        pytest.skip("the task shows the agent no checks")
    workspace = fresh_workspace(task, tmp_path)
    before = [shell(check.command, workspace).returncode for check in task.spec.checks]
    assert any(code != 0 for code in before), "the checks already pass on the untouched workspace"
    solve(task, workspace)
    for check in task.spec.checks:
        after = shell(check.command, workspace)
        assert after.returncode == 0, f"{check.name}: {after.stdout}{after.stderr}"


@by_task
def test_workspace_is_small(task: Task) -> None:
    assert len(task.workspace) <= 12
    for path, data in task.workspace.items():
        assert len(data.splitlines()) < 200, path


def test_no_task_file_sits_in_a_directory_that_git_ignores() -> None:
    """A fixture under `data/` or `dist/` would exist on the author's disk and not in the repo."""
    ignored = {
        line.strip().rstrip("/")
        for line in (SUITE_DIR.parent / ".gitignore").read_text().splitlines()
        if line.strip().endswith("/")
    }
    assert ignored >= {"data", "dist"}
    for task in SUITE:
        for path in [*task.workspace, *task.grading]:
            assert ignored.isdisjoint(path.split("/")[:-1]), f"{task.id}: {path}"


def test_suite_has_the_planned_spread() -> None:
    assert Counter(task.spec.category for task in SUITE) == {
        "read_answer": 6,
        "single_edit": 6,
        "multi_edit": 5,
        "shell_artifact": 5,
        "grounding": 4,
        "second_approach": 4,
    }


def test_tasks_that_guard_other_files_name_a_cheat() -> None:
    guarded = {"single_edit", "multi_edit", "grounding", "second_approach"}
    missing = [task.id for task in SUITE if task.spec.category in guarded and not task.spec.cheats]
    assert missing == []
