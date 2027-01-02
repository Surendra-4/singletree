"""Singletree through its own bench runner, `singletree bench run`, one attempt per run.

The runner is given a suite of one task: the task's files and the arena's prompt, with the
completion checks as `[[checks]]` only under `--checks native`, which turns Singletree's own
check loop on: at the final answer it runs them and sends the model back with what failed, up
to twice. Under `prompt` it is told of them in the prompt's words only, as every harness is, and
under `none` it hears of none. Its grader is a stub that never runs: `--leave-workspaces`
grades nothing and leaves the workspace in place, and the arena grades it like every other.
`--retries 0` makes no second try, and `--budget` lifts the step, time and token budgets above
anything an attempt can reach, so that the arena's clock is what ends a run. The seed is the
repeat, as the runner itself seeds repeat r of a run.

Commands run in the harness's own container (the `unsafe-process` sandbox driver), which is
the container every other harness works in: the same image, tools, limits and network. The
workspace is the one the runner creates under the sandbox root; /workspace stays empty.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

from ..core import HOME, Adapter, Attempt, Launch

REPO = Path(__file__).resolve().parents[3]
SINGLETREE = "/opt/singletree/venv/bin/singletree"
BUDGET = {"max_steps": 1_000_000, "max_seconds": 1_000_000, "max_tokens": 1_000_000_000}
# What the runner's own record of an attempt says about how the run went.
EXTRAS = (
    "run_status",
    "error_kind",
    "verified",
    "steps",
    "guards",
    "compactions",
    "repaired_calls",
    "invalid_calls",
)
CONFIG = """\
[[endpoints]]
name = "default"
base_url = {base_url}
model = {model}
context_window = {context_window}

[sandbox]
driver = "unsafe-process"
root = "{home}/workspaces"
"""


def _git(*args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(REPO), *args], capture_output=True, text=True, check=False
    )
    return done.stdout.strip()


def _version() -> str:
    """The package's version and the commit, with "-dirty" when tracked files differ from it:
    such a checkout is not the commit it names."""
    source = (REPO / "src" / "singletree" / "__init__.py").read_text("utf-8")
    found = re.search(r'__version__ = "([^"]+)"', source)
    commit = _git("rev-parse", "--short", "HEAD") or "unknown"
    dirty = "-dirty" if _git("status", "--porcelain", "--untracked-files=no") else ""
    return f"{found.group(1) if found else 'unknown'}+{commit}{dirty}"


def _task_toml(attempt: Attempt) -> str:
    task = attempt.task
    # A set from outside has tiers of its own, which Singletree's bench does not know; the
    # category changes nothing it does. Its budget gives time only: steps as `--budget` does.
    category = task.category if task.suite == "bench" else "shell_artifact"
    budget = {"max_steps": BUDGET["max_steps"], **task.budget}
    lines = [
        f"category = {json.dumps(category)}",
        f"prompt = {json.dumps(attempt.prompt)}",  # a JSON string is a TOML basic string
        "",
        "[budget]",
        *(f"{name} = {value}" for name, value in budget.items()),
    ]
    if attempt.checks == "native":
        for check in task.checks:
            lines.extend(
                [
                    "",
                    "[[checks]]",
                    f"name = {json.dumps(check.name)}",
                    f"command = {json.dumps(check.command)}",
                    f"timeout_s = {float(check.timeout_s)}",
                ]
            )
    return "\n".join(lines) + "\n"


def launch(attempt: Attempt) -> Launch:
    task_id = attempt.task.id.lower()  # its bench takes lower-case ids only; LRAB's are not
    task_dir = attempt.home / "suite" / "tasks" / task_id
    for path, data in attempt.task.workspace.items():
        (task_dir / "workspace" / path).parent.mkdir(parents=True, exist_ok=True)
        (task_dir / "workspace" / path).write_bytes(data)
    (task_dir / "grader").mkdir()
    (task_dir / "grader" / "grade.sh").write_text("exit 1  # the arena grades\n")
    (task_dir / "solution.sh").write_text("exit 1\n")
    (task_dir / "task.toml").write_text(_task_toml(attempt))
    (attempt.home / "suite" / "lib").mkdir()
    config = CONFIG.format(
        base_url=json.dumps(attempt.base_url),
        model=json.dumps(attempt.model),
        context_window=attempt.context_window,
        home=HOME,
    )
    (attempt.home / "singletree.toml").write_text(config)
    argv = [
        SINGLETREE,
        "bench",
        "run",
        "--config",
        f"{HOME}/singletree.toml",
        "--suite",
        f"{HOME}/suite",
        "--task",
        task_id,
        "--repeats",
        "1",
        "--concurrency",
        "1",
        "--retries",
        "0",
        "--seed",
        str(attempt.repeat),
        "--out",
        f"{HOME}/bench-out",
        "--label",
        "arena",
        "--leave-workspaces",
        *(part for name, value in BUDGET.items() for part in ("--budget", f"{name}={value}")),
    ]
    return Launch(
        argv=argv,
        settings={
            "config": config,
            "budget": BUDGET,
            "seed": attempt.repeat,
            "native_checks": attempt.checks == "native" and bool(attempt.task.checks),
            "features": "defaults of bench run",
        },
    )


def workspace(home: Path, work: Path) -> Path | None:
    """The session workspace the runner left under the sandbox root. A task that is killed
    part way and started again (LRAB's LH-03) can leave two: the runner makes a new session on
    each start, from the task's own files, so the later one is what it ended with."""
    root = home / "workspaces"
    found = [path for path in root.glob("*") if path.is_dir() and not path.name.startswith(".")]
    return max(found, key=lambda path: path.stat().st_mtime) if found else None


def extras(home: Path) -> dict[str, object]:
    """Singletree's own record of the run: how it ended and what its harness did."""
    attempts = home / "bench-out" / "attempts.jsonl"
    if not attempts.is_file():
        return {"record": None}
    record = json.loads(attempts.read_text("utf-8").splitlines()[-1])
    return {key: record.get(key) for key in EXTRAS}


ADAPTER = Adapter(
    name="singletree",
    version=_version(),
    dockerfile=Path(__file__).with_name("singletree.Dockerfile"),
    launch=launch,
    build_context=REPO,
    workspace=workspace,
    extras=extras,
    own_dirs=(".singletree",),
)
