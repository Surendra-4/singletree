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
import sys
from collections.abc import AsyncIterator, Callable, Coroutine, Sequence
from dataclasses import dataclass
from pathlib import Path

from singletree.bench.ablate import (
    BASELINE,
    AblationReport,
    Variant,
    analyse,
    profile_from,
    render_markdown,
    run_ablation,
    variant_of,
    variants,
)
from singletree.bench.load import add_load_command
from singletree.bench.profiles import write_profile
from singletree.bench.runner import AttemptRecord, run_tasks
from singletree.bench.stats import pass_at_k, pass_hat_k, pass_rate
from singletree.bench.tasks import Task, load_suite
from singletree.config import ServerConfig
from singletree.events import Event, Features, SessionConfig
from singletree.protocols import SingletreeError
from singletree.runtime import Runtime, build_runtime
from singletree.settings import load_config

MIN_ABLATION_TASKS = 3  # fewer tasks cannot support an interval over tasks


class _ResultFiles:
    """Writes each attempt as it finishes: a line in `attempts.jsonl` and the session's log."""

    def __init__(self, out: Path) -> None:
        self.out = out
        self.attempts = out / "attempts.jsonl"
        self._lock = asyncio.Lock()

    def prepare(self, *, resume: bool) -> list[AttemptRecord]:
        """Make the folder and return the attempts an earlier run left in it. Without
        `resume` there must be none: results of two runs are never mixed by accident."""
        self.out.mkdir(parents=True, exist_ok=True)
        if not self.attempts.exists():
            return []
        if not resume:
            raise ValueError(
                f"{self.out} already holds results; choose another --out, or pass --resume to "
                "go on with the run that wrote them"
            )
        lines = self.attempts.read_text("utf-8").splitlines()
        return [AttemptRecord.model_validate_json(line) for line in lines]

    async def __call__(self, record: AttemptRecord, events: Sequence[Event]) -> None:
        async with self._lock:
            await asyncio.to_thread(self._write, record, events)

    def _write(self, record: AttemptRecord, events: Sequence[Event]) -> None:
        log = self.out / "sessions" / record.config / f"{record.task}.{record.repeat}.jsonl"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text("".join(event.model_dump_json() + "\n" for event in events), "utf-8")
        with self.attempts.open("a", encoding="utf-8") as lines:
            lines.write(record.model_dump_json(by_alias=True) + "\n")


@dataclass(frozen=True, slots=True)
class _Job:
    runtime: Runtime
    server: ServerConfig
    model: str  # the endpoint's model id, which names the profile
    tasks: list[Task]
    files: _ResultFiles
    measured: list[AttemptRecord]  # what an interrupted run already recorded, with --resume


@contextlib.asynccontextmanager
async def _job(args: argparse.Namespace) -> AsyncIterator[_Job]:
    tasks = await asyncio.to_thread(load_suite, args.suite, args.task or ())
    server = await asyncio.to_thread(load_config, args.config)
    files = _ResultFiles(args.out)
    measured = await asyncio.to_thread(files.prepare, resume=args.resume)
    runtime = await build_runtime(server.model_copy(update={"database_url": "memory://"}))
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
    async with _job(args) as job:
        records = await run_tasks(
            job.runtime,
            job.tasks,
            config,
            label=label,
            repeats=args.repeats,
            concurrency=args.concurrency,
            on_attempt=job.files,
            measured=job.measured,
        )
    passes: dict[str, list[bool]] = {}
    for record in records:
        passes.setdefault(record.task, []).append(record.passed)
    rate, k = pass_rate(passes), args.repeats
    sys.stdout.write(
        f"{label} on {job.model}: {len(passes)} tasks x {k} repeats, pass rate {rate.value:.1%} "
        f"(95% interval {rate.low:.1%} to {rate.high:.1%}), pass@{k} {pass_at_k(passes, k):.1%}, "
        f"pass^{k} {pass_hat_k(passes, k):.1%}\nresults: {job.files.attempts}\n"
    )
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
        published: list[tuple[AblationReport, Path]] = []

        def publish(
            records: Sequence[AttemptRecord], done: Sequence[Variant]
        ) -> tuple[AblationReport, Path]:
            report = analyse(
                records, done, model=job.model, seed=args.seed, pending=changed[len(done) :]
            )
            (args.out / "report.md").write_text(render_markdown(report), "utf-8")
            (args.out / "report.json").write_text(report.model_dump_json(indent=2) + "\n", "utf-8")
            return report, write_profile(profiles, profile_from(report))

        async def report_on(records: Sequence[AttemptRecord], done: Sequence[Variant]) -> None:
            published.append(await asyncio.to_thread(publish, tuple(records), done))

        await run_ablation(
            job.runtime,
            job.tasks,
            baseline,
            changed,
            repeats=args.repeats,
            concurrency=args.concurrency,
            on_attempt=job.files,
            on_variant=report_on,
            measured=job.measured,
        )
    report, profile = published[-1]
    sys.stdout.write(
        f"{render_markdown(report)}\nreport: {args.out / 'report.md'}\nprofile: {profile}\n"
    )
    return 0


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


def _label(text: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._=,-]*", text):
        raise argparse.ArgumentTypeError("use letters, digits and . _ = , - only")
    return text


def _assignment(text: str) -> tuple[str, str]:
    if not re.fullmatch(r"[a-z_]+=[a-z_]+", text):
        raise argparse.ArgumentTypeError("expected FIELD=VALUE, for example repair=false")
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
    common.add_argument("--seed", type=int, default=0, help="repeat r samples with seed + r")
    common.add_argument("--out", type=Path, default=Path("bench-results"), help="results folder")
    common.add_argument(
        "--resume",
        action="store_true",
        help="go on with an interrupted run: attempts already in --out are kept, not run again",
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
        "--profiles",
        type=Path,
        help="profile directory (default: the config's profiles_dir, else profiles/)",
    )
    ablate.set_defaults(func=_command(_ablate))

    add_load_command(commands)
