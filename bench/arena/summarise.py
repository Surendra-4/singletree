"""Pass rates per harness from `attempts.jsonl` files:

    PYTHONPATH=bench python3 -m arena.summarise [--arms] OUT/attempts.jsonl [MORE.jsonl ...]

Each attempt is a pass, a fail, a rig error or skipped. Rig errors and skipped attempts are
listed and never counted in a rate. Per arm, two tables: each harness over its own conclusive
attempts (passes and fails), and every harness over the (task, repeat) pairs that are
conclusive for all of them, which compares like with like when attempts were lost.

Files may be given together (say, the two parts of a workflow run). Attempts that differ in
task set, model, thinking, checks, budget, sampling or a harness's version (Singletree's names
its commit) are refused, unless `--arms` keeps them apart: one arm per set of conditions, and a
harness in two versions as two rows. The same attempt twice in an arm is an error. A run.json
beside a file adds the attempts it planned that have no line (a run killed outright), as skipped.

A task set from outside (LRAB) keeps its own clock per task, so its budget is no condition, and
its scorer gives each attempt a score from 0 to 1: both tables then add the mean score, the
set's own measure, beside the pass rate (full marks).
"""

from __future__ import annotations

import json
import sys
from collections import Counter, defaultdict
from collections.abc import Sequence
from pathlib import Path
from statistics import mean, median
from typing import Any

ARM = ("suite", "model", "thinking", "checks", "budget_s", "sampling", "temp")  # its conditions
NOT_COUNTED = ("rig_error", "skipped")
MEAN_SCORE = ("mean_score", "{:.3f}")  # a column for a task set with its own scorer
COLUMNS = (
    ("harness", "{}"),
    ("planned", "{}"),
    ("conclusive", "{}"),
    ("passes", "{}"),
    ("pass_rate", "{:.2f}"),
    ("timeouts", "{}"),
    ("rig_errors", "{}"),
    ("skipped", "{}"),
    ("median_s", "{:.0f}"),
    ("calls", "{:.1f}"),
    ("first_req_tok", "{:.0f}"),
    ("prompt_tok", "{:.0f}"),
    ("cached_tok", "{:.0f}"),
    ("gen_tok", "{:.0f}"),
    ("no_tool_call", "{}"),
)
PAIRED = (("harness", "{}"), ("passes", "{}"), ("pass_rate", "{:.2f}"))


def status(record: dict[str, Any]) -> str:
    """pass, fail, rig_error or skipped. Lines written before `status` existed have none."""
    if record.get("status"):
        return str(record["status"])
    if record.get("rig_error"):
        return "rig_error"
    return "pass" if record.get("pass") else "fail"


def _row(record: dict[str, Any]) -> str:
    return str(record.get("row") or record["harness"])


def arm(record: dict[str, Any]) -> tuple[Any, ...]:
    """The conditions an attempt ran under. Lines from before task sets had no suite: the
    project's own. A set from outside has its own clock per task, which is no condition."""
    suite = record.get("suite") or "bench"
    conditions = {**{key: record.get(key) for key in ARM}, "suite": suite}
    if suite != "bench":
        conditions["budget_s"] = None
    return tuple(conditions[key] for key in ARM)


def _average(values: Sequence[float | None], pick: Any = mean) -> float | None:
    known = [value for value in values if value is not None]
    return float(pick(known)) if known else None


def _asked_for_a_tool(record: dict[str, Any]) -> bool:
    """Whether any answer asked for a tool: a native call, an action that names a tool in the
    schema the harness asked for (Singletree's), or text that looks like a call. The same
    question of every harness's traffic."""
    responses = record.get("responses") or {}
    kinds = ("tool_call", "structured_tool_call", "text_tool_call")
    return any(responses.get(kind) for kind in kinds)


def rows(records: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Per harness: how its planned attempts ended, and the rest over its conclusive ones."""
    found = []
    for name in sorted({_row(record) for record in records}):
        mine = [record for record in records if _row(record) == name]
        kept = [record for record in mine if status(record) not in NOT_COUNTED]
        passes = sum(1 for record in kept if status(record) == "pass")
        found.append(
            {
                "harness": name,
                "planned": len(mine),
                "conclusive": len(kept),
                "passes": passes,
                "pass_rate": passes / len(kept) if kept else None,
                "mean_score": _average([record.get("score") for record in kept]),
                "timeouts": sum(1 for record in kept if record.get("timed_out")),
                "rig_errors": sum(1 for record in mine if status(record) == "rig_error"),
                "skipped": sum(1 for record in mine if status(record) == "skipped"),
                "median_s": _average([record.get("seconds") for record in kept], median),
                "calls": _average([record.get("model_calls") for record in kept]),
                "first_req_tok": _average([record.get("first_request_tokens") for record in kept]),
                "prompt_tok": _average([record.get("prompt_tokens") for record in kept]),
                "cached_tok": _average([record.get("cached_tokens") for record in kept]),
                "gen_tok": _average([record.get("generated_tokens") for record in kept]),
                "no_tool_call": sum(1 for record in kept if not _asked_for_a_tool(record)),
            }
        )
    return found


def paired(records: Sequence[dict[str, Any]]) -> tuple[list[dict[str, Any]], int, int]:
    """Pass rates over the (task, repeat) pairs conclusive for every harness in `records`, the
    number of those pairs, and the number of pairs there are."""
    names = sorted({_row(record) for record in records})
    pairs: dict[tuple[str, int], dict[str, dict[str, Any]]] = defaultdict(dict)
    for record in records:
        pairs[(record["task"], record["repeat"])][_row(record)] = record
    kept = [
        seen
        for seen in pairs.values()
        if all(name in seen and status(seen[name]) not in NOT_COUNTED for name in names)
    ]
    found = []
    for name in names:
        passes = sum(1 for seen in kept if status(seen[name]) == "pass")
        found.append(
            {
                "harness": name,
                "passes": passes,
                "pass_rate": passes / len(kept) if kept else None,
                "mean_score": _average([seen[name].get("score") for seen in kept]),
            }
        )
    return found, len(kept), len(pairs)


def render(found: Sequence[dict[str, Any]], columns: Sequence[tuple[str, str]] = COLUMNS) -> str:
    cells = [[name for name, _ in columns]]
    for row in found:
        cells.append(
            ["-" if row[name] is None else shape.format(row[name]) for name, shape in columns]
        )
    widths = [max(len(line[index]) for line in cells) for index in range(len(columns))]
    return "\n".join(
        "  ".join(cell.rjust(width) for cell, width in zip(line, widths, strict=True))
        for line in cells
    )


def describe(conditions: tuple[Any, ...]) -> str:
    suite, model, thinking, checks, budget, sampling, temp = conditions
    if checks == "native":
        checks = "native (Singletree's check loop on)"
    if sampling == "equal":
        sampling = f"equal, server default temperature {temp}"
    told = (
        f"model {model}, thinking {thinking}, checks {checks}, sampling {sampling}, "
        f"budget {budget} s"
    )
    if suite != "bench":
        told = f"task set {suite}, " + told.replace(f"budget {budget} s", "its own clock per task")
    return told


def _read(path: Path) -> tuple[list[dict[str, Any]], int]:
    """A file's attempts, plus the planned ones its run.json has and it has not; and how many
    lines could not be read (one a kill cut short)."""
    records, unreadable = [], 0
    for line in path.read_text("utf-8", errors="replace").splitlines():
        try:
            record = json.loads(line) if line.strip() else None
        except ValueError:
            unreadable += 1
            continue
        if isinstance(record, dict):
            records.append(record)
    conditions_path = path.parent / "run.json"
    if not conditions_path.is_file():
        return records, unreadable
    conditions = json.loads(conditions_path.read_text("utf-8"))
    have = {(record["task"], record["repeat"], record["harness"]) for record in records}
    for task, repeat, harness in conditions.get("planned", ()):
        if (task, repeat, harness) not in have:
            records.append(
                {
                    "harness": harness,
                    "harness_version": conditions["harnesses"].get(harness),
                    "task": task,
                    "repeat": repeat,
                    **{key: conditions.get(key) for key in ARM},
                    "status": "skipped",
                    "reason": "no line: the run ended before it could record this attempt",
                    "pass": False,
                }
            )
    return records, unreadable


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    apart = "--arms" in args
    paths = [Path(arg) for arg in args if arg != "--arms"]
    if not paths:
        sys.stderr.write(__doc__ or "")
        return 2
    records: list[dict[str, Any]] = []
    unreadable = 0
    for path in paths:
        found, bad = _read(path)
        records.extend(found)
        unreadable += bad
    arms: dict[tuple[Any, ...], list[dict[str, Any]]] = defaultdict(list)
    versions: dict[str, set[str]] = defaultdict(set)
    for record in records:
        arms[arm(record)].append(record)
        versions[record["harness"]].add(str(record.get("harness_version")))
    split = {name: sorted(found) for name, found in versions.items() if len(found) > 1}
    if not apart and (len(arms) > 1 or split):
        sys.stderr.write(
            "these attempts ran under different conditions (--arms keeps them apart):\n"
        )
        for conditions in sorted(arms, key=str):
            sys.stderr.write(f"  {describe(conditions)}\n")
        for name, found in sorted(split.items()):
            sys.stderr.write(f"  {name} in versions {', '.join(found)}\n")
        return 2
    for record in records:
        if record["harness"] in split:
            record["row"] = f"{record['harness']} {record.get('harness_version')}"
    twice = [
        f"{task}.{repeat} {row} ({describe(conditions)})"
        for conditions, mine in arms.items()
        for (row, task, repeat), count in Counter(
            (_row(record), record["task"], record["repeat"]) for record in mine
        ).items()
        if count > 1
    ]
    if twice:
        sys.stderr.write("the same attempt is there more than once:\n")
        sys.stderr.writelines(f"  {line}\n" for line in sorted(twice))
        return 2
    out = sys.stdout
    if unreadable:
        out.write(f"{unreadable} lines could not be read and are left out\n")
    for conditions in sorted(arms, key=str):
        mine = arms[conditions]
        scored = conditions[0] != "bench"  # the suite: a set with its own scorer
        columns = (*COLUMNS[:5], MEAN_SCORE, *COLUMNS[5:]) if scored else COLUMNS
        out.write(f"{describe(conditions)}\n\nEach harness over its conclusive attempts:\n")
        out.write(render(rows(mine), columns) + "\n\n")
        found, kept, pairs = paired(mine)
        out.write(
            f"Over the {kept} (task, repeat) pairs conclusive for every harness"
            f" ({pairs - kept} of {pairs} left out):\n"
        )
        out.write(render(found, (*PAIRED, MEAN_SCORE) if scored else PAIRED) + "\n")
        lost = sorted(
            (record for record in mine if status(record) in NOT_COUNTED),
            key=lambda record: (record["task"], record["repeat"], _row(record)),
        )
        if lost:
            out.write(f"\nNot counted ({len(lost)}):\n")
            for record in lost:
                why = record.get("rig_error") or record.get("reason")
                out.write(f"  {record['task']}.{record['repeat']} {_row(record)}: ")
                out.write(f"{status(record)}: {why}\n")
        out.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
