"""`python3 -m arena fetch|build|tasks|run`, from the repository root with PYTHONPATH=bench."""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from . import harnesses, lrab, rig
from .core import CHECKS, SAMPLING, THINKING, Task, load_tasks

# bench: the project's own tasks (bench/tasks); the rest: task sets from outside, with their
# own workspace, clock and scorer (lrab.py).
SUITES = ("bench", *lrab.SETS)


def _tasks(suite: str, ids: list[str], cache: Path | None) -> list[Task]:
    if suite == "bench":
        return load_tasks(rig.SUITE_DIR, ids)
    if cache is None:
        raise ValueError(f"--suite {suite} needs --cache, where its files are fetched to")
    return lrab.load_tasks(lrab.fetch(cache), suite, ids)


def _list(text: str) -> list[str]:
    return [item.strip() for item in text.split(",") if item.strip()]


def _positive(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return value


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="arena", description="Agent harnesses on the same tasks, model server and clock."
    )
    commands = parser.add_subparsers(dest="command", required=True)

    fetch = commands.add_parser("fetch", help="download llama.cpp and a model")
    fetch.add_argument("--model", choices=sorted(rig.MODELS), required=True)
    fetch.add_argument("--cache", type=Path, required=True, help="where downloads are kept")

    build = commands.add_parser("build", help="build arena-base and the harnesses' images")
    build.add_argument("--harness", type=_list, required=True, help="names, comma-separated")
    build.add_argument("--suite", choices=SUITES, default="bench", help="the task set to run")

    listing = commands.add_parser("tasks", help="print a task set's ids, one a line")
    listing.add_argument("--suite", choices=SUITES, default="bench")
    listing.add_argument("--cache", type=Path, help="where a set from outside is fetched to")

    run = commands.add_parser("run", help="make the attempts and record them")
    run.add_argument("--harness", type=_list, required=True, help="names, comma-separated")
    run.add_argument(
        "--suite",
        choices=SUITES,
        default="bench",
        help="bench: the project's own tasks; lrab, lrab-heldout: Mingbird's benchmark, fetched"
        " at a pinned commit and run with its own workspace, clock, window and scorer",
    )
    run.add_argument("--task", type=_list, required=True, help="ids, comma-separated, or all")
    run.add_argument("--repeats", type=_positive, default=1)
    run.add_argument(
        "--budget", type=_positive, help="wall-clock s per attempt (bench only; default 1200)"
    )
    run.add_argument(
        "--checks",
        choices=CHECKS,
        default="none",
        help="prompt: every harness is told the task's checks; native: and Singletree runs them",
    )
    run.add_argument(
        "--thinking",
        choices=THINKING,
        default="server-default",
        help="off: the server turns the model's thinking off for every harness alike",
    )
    run.add_argument(
        "--sampling",
        choices=SAMPLING,
        default="shipped",
        help="shipped: no server default, each harness samples as it ships; equal: --temp is the"
        " server's default for requests that send no temperature",
    )
    run.add_argument("--temp", type=float, help="the server's default temperature (equal only)")
    run.add_argument("--model", choices=sorted(rig.MODELS), required=True)
    run.add_argument("--cache", type=Path, required=True, help="where `fetch` put the downloads")
    run.add_argument("--threads", type=_positive, default=os.cpu_count() or 1)
    run.add_argument(
        "--deadline", type=float, help="a Unix time after which no attempt may still be running"
    )
    run.add_argument("--out", type=Path, required=True, help="a new folder for the results")

    args = parser.parse_args(argv)
    if args.command == "run" and (args.sampling == "equal") != (args.temp is not None):
        parser.error("--temp goes with --sampling equal, and only with it")
    if args.command == "run" and args.suite != "bench":
        if args.budget is not None:
            parser.error(f"--suite {args.suite} keeps its own clock per task: no --budget")
        if args.checks != "none":
            parser.error(f"--suite {args.suite} names no checks: --checks none")
    if args.command != "build" and args.cache is not None:  # Docker mounts only absolute paths
        args.cache = args.cache.resolve()
    if args.command == "run":
        args.out = args.out.resolve()
    try:
        if args.command == "fetch":
            server, model = rig.fetch(args.model, args.cache)
            sys.stdout.write(f"{server}\n{model}\n")
        elif args.command == "build":
            packages = () if args.suite == "bench" else lrab.PACKAGES
            rig.build([harnesses.load(name) for name in args.harness], packages)
        elif args.command == "tasks":
            ids = [task.id for task in _tasks(args.suite, ["all"], args.cache)]
            sys.stdout.write("".join(f"{task_id}\n" for task_id in ids))
        else:
            adapters = [harnesses.load(name) for name in args.harness]
            tasks = _tasks(args.suite, args.task, args.cache)
            binary, model = rig.fetch(args.model, args.cache)
            server = rig.ModelServer(
                binary, model, rig.bridge_address(), args.threads, args.thinking, args.temp
            )
            if args.suite == "bench":
                budget = args.budget or 1200
            else:
                budget, server.context = None, lrab.CONTEXT_WINDOW
            attempts = rig.Run(args.out, server, args.checks, budget)
            attempts.prepare(adapters, tasks)
            attempts.run_all(adapters, tasks, args.repeats, args.deadline)
    except (rig.RigError, ValueError, OSError) as error:
        sys.stderr.write(f"arena: {error}\n")
        return 2
    except rig.Stopped as stop:
        sys.stderr.write(f"arena: stopped by {stop}; attempts.jsonl records what was not made\n")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
