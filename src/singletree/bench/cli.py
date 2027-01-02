"""`singletree bench run` and `singletree bench ablate`; `bench load` is registered here too.

Both load a server configuration the way `singletree serve` does (the file, then `SINGLETREE_*`
overrides) for its model endpoints and sandbox, but keep their sessions in a private in-memory
store: the bench must be the only worker on its store, and what it leaves behind is the results
directory, not rows in the server's database.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import re
import signal
import subprocess
import sys
from collections.abc import AsyncIterator, Callable, Coroutine, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from singletree import __version__
from singletree.bench.ablate import (
    BASELINE,
    MIN_PAIRS,
    AblationReport,
    analyse,
    configurations,
    decisions,
    profile_from,
    render_markdown,
    variant_of,
    variants,
)
from singletree.bench.load import add_load_command
from singletree.bench.profiles import write_profile
from singletree.bench.results import configuration_result, describe, left_out, speed
from singletree.bench.runner import AttemptRecord, read_attempt, run_tasks
from singletree.bench.tasks import Task, load_suite
from singletree.config import ServerConfig
from singletree.events import Budgets, Event, Features, SessionConfig
from singletree.protocols import SingletreeError
from singletree.runtime import Runtime, build_runtime
from singletree.settings import load_config

MIN_ABLATION_TASKS = 3  # fewer tasks cannot support an interval over tasks


class _ResultFiles:
    """Writes each try of an attempt as it finishes: a line in `attempts.jsonl` and the
    session's log. The log under an attempt's plain name is that of its last try."""

    def __init__(self, out: Path) -> None:
        self.out = out
        self.attempts = out / "attempts.jsonl"
        self._lock = asyncio.Lock()

    def prepare(self, *, resume: bool) -> list[AttemptRecord]:
        """Make the folder and return the records an earlier run left in it, oldest first.
        Without `resume` there must be none: results of two runs are never mixed by accident."""
        self.out.mkdir(parents=True, exist_ok=True)
        if not self.attempts.exists():
            return []
        if not resume:
            raise ValueError(
                f"{self.out} already holds results; choose another --out, or pass --resume to "
                "go on with the run that wrote them"
            )
        lines = self.attempts.read_text("utf-8").splitlines()
        return [read_attempt(line) for line in lines]

    async def __call__(self, record: AttemptRecord, events: Sequence[Event]) -> None:
        async with self._lock:
            await asyncio.to_thread(self._write, record, events)

    def _write(self, record: AttemptRecord, events: Sequence[Event]) -> None:
        log = self.out / "sessions" / record.config / f"{record.task}.{record.repeat}.jsonl"
        log.parent.mkdir(parents=True, exist_ok=True)
        if log.exists():
            earlier = len(list(log.parent.glob(f"{log.stem}.try*.jsonl"))) + 1
            log.rename(log.with_name(f"{log.stem}.try{earlier}.jsonl"))
        log.write_text("".join(event.model_dump_json() + "\n" for event in events), "utf-8")
        with self.attempts.open("a", encoding="utf-8") as lines:
            lines.write(record.model_dump_json(by_alias=True) + "\n")


def _write_whole(path: Path, text: str) -> None:
    """Put `text` at `path` in one step: who reads the file meanwhile, or after the process was
    killed half way, finds the earlier text whole."""
    staged = path.with_name(f"{path.name}.tmp")
    staged.write_text(text, "utf-8")
    staged.replace(path)


@dataclass(frozen=True, slots=True)
class _Job:
    runtime: Runtime
    server: ServerConfig
    model: str  # the endpoint's model id, which names the profile
    tasks: list[Task]
    files: _ResultFiles
    measured: list[AttemptRecord]  # what earlier runs recorded, with --resume


@contextlib.asynccontextmanager
async def _job(args: argparse.Namespace) -> AsyncIterator[_Job]:
    tasks = await asyncio.to_thread(load_suite, args.suite, args.task or ())
    server = await asyncio.to_thread(load_config, args.config)
    files = _ResultFiles(args.out)
    measured = await asyncio.to_thread(files.prepare, resume=args.resume)
    # No fallbacks: an attempt that another model finished would count for the one measured.
    alone = tuple(each.model_copy(update={"fallback": None}) for each in server.endpoints)
    runtime = await build_runtime(
        server.model_copy(update={"database_url": "memory://", "endpoints": alone})
    )
    try:
        endpoint, _ = runtime.models.get(args.model)
        yield _Job(
            runtime=runtime,
            server=server,
            model=endpoint.model,
            tasks=tasks,
            files=files,
            measured=measured,
        )
    finally:
        await runtime.close()


async def _run(args: argparse.Namespace) -> int:
    features = Features.model_validate(dict(args.set or ()))
    config = SessionConfig(model=args.model, features=features, seed=args.seed)
    label = args.label or ",".join(f"{name}={value}" for name, value in args.set or ()) or BASELINE
    chosen = dict(args.budget or ())
    budget = Budgets.model_validate(chosen).model_dump(include=set(chosen))
    async with _job(args) as job:
        records = await run_tasks(
            job.runtime,
            job.tasks,
            {label: config},
            repeats=args.repeats,
            concurrency=args.concurrency,
            seed=args.seed,
            retries=args.retries,
            on_attempt=job.files,
            measured=job.measured,
            budget=budget,
            grade=not args.leave_workspaces,
        )
    result = configuration_result(label, records, repeats=args.repeats)
    tokens_per_s, first_token = speed(result)
    lines = [
        f"{label} on {job.model}: {len(job.tasks)} tasks x {args.repeats} repeats, "
        + describe(result, repeats=args.repeats),
        *(f"inconclusive, {line}" for line in left_out(result)),
        f"median speed: {tokens_per_s} tokens/s, first token {first_token}",
        f"results: {job.files.attempts}",
    ]
    if args.leave_workspaces:
        lines.append(f"not graded: the workspaces are left under {job.server.sandbox.root}")
    sys.stdout.write("\n".join(lines) + "\n")
    return 0


async def _ablate(args: argparse.Namespace) -> int:
    baseline = SessionConfig(model=args.model, seed=args.seed)
    fields = args.field or ()
    named = [variant_of(baseline.features, name, value) for name, value in args.variant or ()]
    swept = variants(baseline.features, fields) if fields or not named else []
    changed = list(dict.fromkeys([*swept, *named]))
    async with _job(args) as job:
        if len(job.tasks) < MIN_ABLATION_TASKS:
            raise ValueError(f"an ablation needs at least {MIN_ABLATION_TASKS} tasks")
        profiles = args.profiles or job.server.profiles_dir or Path("profiles")

        def write_report(records: Sequence[AttemptRecord]) -> AblationReport:
            report = analyse(
                records,
                changed,
                model=job.model,
                tasks=[task.id for task in job.tasks],
                repeats=args.repeats,
                min_pairs=args.min_pairs,
                seed=args.seed,
            )
            _write_whole(args.out / "report.md", render_markdown(report))
            _write_whole(args.out / "report.json", report.model_dump_json(indent=2) + "\n")
            return report

        async def report_so_far(records: Sequence[AttemptRecord]) -> None:
            await asyncio.to_thread(write_report, records)

        records = await run_tasks(
            job.runtime,
            job.tasks,
            configurations(baseline, changed),
            repeats=args.repeats,
            concurrency=args.concurrency,
            seed=args.seed,
            retries=args.retries,
            on_attempt=job.files,
            on_block=report_so_far,
            measured=job.measured,
        )
        report = await asyncio.to_thread(write_report, records)
        commit = await asyncio.to_thread(_commit, Path(__file__))
        notes = [
            f"Written by `singletree bench ablate` on {datetime.now(UTC):%Y-%m-%d}, singletree "
            f"{__version__}, {f'commit {commit}' if commit else 'commit not known'}.",
            f"Measured on {report.tasks} tasks x {report.repeats} repeats per configuration, "
            f"seed {report.seed}. Against the defaults:",
            *decisions(report),
        ]
        profile = await asyncio.to_thread(write_profile, profiles, profile_from(report), notes)
    sys.stdout.write(
        f"{render_markdown(report)}\nreport: {args.out / 'report.md'}\nprofile: {profile}\n"
    )
    return 0


def _commit(source: Path) -> str | None:
    """The commit `source` is checked out at, or None when git does not track it: the code was
    installed as a package, or copied without its repository."""
    git = ["git", "-C", str(source.parent)]
    answer = ""
    for question in (
        ["ls-files", "--error-unmatch", source.name],  # a venv may lie in some other repository
        ["describe", "--always", "--dirty", "--exclude=*"],
    ):
        try:
            done = subprocess.run([*git, *question], capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if done.returncode != 0:
            return None
        answer = done.stdout.strip()
    return answer


_Work = Callable[[argparse.Namespace], Coroutine[None, None, int]]


_TERMINATED = 128 + signal.SIGTERM


async def _stoppable(work: Coroutine[None, None, int]) -> int:
    """Run a command so that SIGTERM cancels it. A bench runs for hours under `nohup`, and
    `kill` must leave no sandbox behind: cancelling unwinds every attempt's cleanup."""
    task = asyncio.ensure_future(work)
    loop = asyncio.get_running_loop()
    loop.add_signal_handler(signal.SIGTERM, task.cancel)
    try:
        return await task
    finally:
        loop.remove_signal_handler(signal.SIGTERM)


def _command(work: _Work) -> Callable[[argparse.Namespace], int]:
    """Wrap an async command so that bad input ends in a message and exit code 2, and
    SIGTERM in a clean stop."""

    def command(args: argparse.Namespace) -> int:
        try:
            return asyncio.run(_stoppable(work(args)))
        except asyncio.CancelledError:
            sys.stderr.write("singletree bench: stopped by SIGTERM\n")
            return _TERMINATED
        except (SingletreeError, ValueError, OSError) as error:
            sys.stderr.write(f"singletree bench: {error}\n")
            return 2

    return command


def _at_least_one(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return value


def _not_negative(text: str) -> int:
    value = int(text)
    if value < 0:
        raise argparse.ArgumentTypeError("must be 0 or more")
    return value


def _share(text: str) -> float:
    value = float(text)
    if not 0 < value <= 1:
        raise argparse.ArgumentTypeError("must be above 0 and at most 1")
    return value


def _label(text: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._=,-]*", text):
        raise argparse.ArgumentTypeError("use letters, digits and . _ = , - only")
    return text


def _assignment(text: str) -> tuple[str, str]:
    if not re.fullmatch(r"[a-z_]+=[a-z_]+", text):
        raise argparse.ArgumentTypeError("expected FIELD=VALUE, for example repair=false")
    name, _, value = text.partition("=")
    return name, value


def _budget_assignment(text: str) -> tuple[str, str]:
    if not re.fullmatch(r"[a-z_]+=[0-9]+(\.[0-9]+)?", text):
        raise argparse.ArgumentTypeError("expected FIELD=NUMBER, for example max_seconds=1200")
    name, _, value = text.partition("=")
    return name, value


def add_bench_commands(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register `bench run` and `bench ablate` on the main command line.

    Each command sets `func` on the parsed arguments: call `args.func(args)` and exit with the
    integer it returns.
    """
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--config",
        type=Path,
        required=True,
        help="server configuration (TOML), with SINGLETREE_* overrides applied; its endpoints "
        "and sandbox settings are used",
    )
    common.add_argument("--model", default="default", help="name of the endpoint to measure")
    common.add_argument("--suite", type=Path, default=Path("bench"), help="suite directory")
    common.add_argument("--task", action="append", help="run only this task id (repeatable)")
    common.add_argument("--repeats", type=_at_least_one, default=3, help="attempts per task")
    common.add_argument("--concurrency", type=_at_least_one, default=4, help="attempts at once")
    common.add_argument(
        "--retries",
        type=_not_negative,
        default=2,
        help="how many times an attempt that the machine ended, and not the model, is made "
        "again after all the others (default 2)",
    )
    common.add_argument(
        "--seed",
        type=int,
        default=0,
        help="repeat r samples with seed + r; the seed also gives the order of the work",
    )
    common.add_argument("--out", type=Path, default=Path("bench-results"), help="results folder")
    common.add_argument(
        "--resume",
        action="store_true",
        help="go on with the run that left its results in --out: only the attempts that are "
        "missing or inconclusive are made",
    )

    bench = subparsers.add_parser("bench", help="measure a model on the task suite")
    commands = bench.add_subparsers(dest="bench_command", required=True)

    run = commands.add_parser("run", parents=[common], help="run the suite under one config")
    run.add_argument(
        "--set",
        action="append",
        type=_assignment,
        metavar="FIELD=VALUE",
        help="change a switch from its default, for example grounding=off (repeatable)",
    )
    run.add_argument("--label", type=_label, help="name of this configuration in the results")
    run.add_argument(
        "--budget",
        action="append",
        type=_budget_assignment,
        metavar="FIELD=NUMBER",
        help="set a run budget for every task, over the task's own, for example "
        "max_tokens=10000000 (repeatable)",
    )
    run.add_argument(
        "--leave-workspaces",
        action="store_true",
        help="grade nothing and remove nothing: each workspace is left under the sandbox root "
        "as the run left it, for a grader outside the bench, and every record says not passed",
    )
    run.set_defaults(func=_command(_run))

    ablate = commands.add_parser(
        "ablate", parents=[common], help="compare each switch change with the default config"
    )
    ablate.add_argument(
        "--field", action="append", help="try every other value of this switch (repeatable)"
    )
    ablate.add_argument(
        "--variant",
        action="append",
        type=_assignment,
        metavar="FIELD=VALUE",
        help="try exactly this change, for example grounding=off (repeatable); with neither "
        "--field nor --variant, every value of every switch is tried",
    )
    ablate.add_argument(
        "--min-pairs",
        type=_share,
        default=MIN_PAIRS,
        metavar="SHARE",
        help="the share of its pairs that must be conclusive for a comparison to get a verdict "
        f"and a place in the profile (default {MIN_PAIRS})",
    )
    ablate.add_argument(
        "--profiles",
        type=Path,
        help="profile directory (default: the config's profiles_dir, else profiles/)",
    )
    ablate.set_defaults(func=_command(_ablate))

    add_load_command(commands)
