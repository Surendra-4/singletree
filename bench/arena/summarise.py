"""Counts and means per harness from `attempts.jsonl` files:

    PYTHONPATH=bench python3 -m arena.summarise OUT/attempts.jsonl [MORE.jsonl ...]

Files of one run (say, the two parts of a workflow run) may be given together. Files whose
attempts differ in model, checks, budget or thinking are refused: those are different conditions.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Sequence
from pathlib import Path
from statistics import mean, median
from typing import Any

COLUMNS = (
    ("harness", "{}"),
    ("attempts", "{}"),
    ("passes", "{}"),
    ("timeouts", "{}"),
    ("rig_errors", "{}"),
    ("median_s", "{:.0f}"),
    ("calls", "{:.1f}"),
    ("first_req_tok", "{:.0f}"),
    ("prompt_tok", "{:.0f}"),
    ("cached_tok", "{:.0f}"),
    ("gen_tok", "{:.0f}"),
    ("no_tool_call", "{}"),
)


def _average(values: Sequence[float | None], pick: Any = mean) -> float | None:
    known = [value for value in values if value is not None]
    return float(pick(known)) if known else None


def _acted(record: dict[str, Any]) -> bool:
    """A native tool call, or a response in the schema the harness asked for: Singletree's JSON
    action is one. The proxy cannot tell an action from a final answer inside such a response."""
    responses = record.get("responses") or {}
    return bool(responses.get("tool_call") or responses.get("structured"))


def rows(records: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    harnesses = sorted({record["harness"] for record in records})
    found = []
    for harness in harnesses:
        mine = [record for record in records if record["harness"] == harness]
        found.append(
            {
                "harness": harness,
                "attempts": len(mine),
                "passes": sum(1 for record in mine if record["pass"]),
                "timeouts": sum(1 for record in mine if record["timed_out"]),
                "rig_errors": sum(1 for record in mine if record.get("rig_error")),
                "median_s": _average([record["seconds"] for record in mine], median),
                "calls": _average([record.get("model_calls") for record in mine]),
                "first_req_tok": _average([record.get("first_request_tokens") for record in mine]),
                "prompt_tok": _average([record.get("prompt_tokens") for record in mine]),
                "cached_tok": _average([record.get("cached_tokens") for record in mine]),
                "gen_tok": _average([record.get("generated_tokens") for record in mine]),
                "no_tool_call": sum(1 for record in mine if not _acted(record)),
            }
        )
    return found


def render(found: Sequence[dict[str, Any]]) -> str:
    cells = [[name for name, _ in COLUMNS]]
    for row in found:
        cells.append(
            ["-" if row[name] is None else shape.format(row[name]) for name, shape in COLUMNS]
        )
    widths = [max(len(line[index]) for line in cells) for index in range(len(COLUMNS))]
    return "\n".join(
        "  ".join(cell.rjust(width) for cell, width in zip(line, widths, strict=True))
        for line in cells
    )


def main(argv: Sequence[str] | None = None) -> int:
    paths = [Path(arg) for arg in (sys.argv[1:] if argv is None else argv)]
    if not paths:
        sys.stderr.write(__doc__ or "")
        return 2
    records = [
        json.loads(line)
        for path in paths
        for line in path.read_text("utf-8").splitlines()
        if line.strip()
    ]
    conditions = {
        (record["model"], record["checks"], record["budget_s"], record.get("thinking"))
        for record in records
    }
    if len(conditions) > 1:
        found = sorted(conditions, key=str)
        sys.stderr.write(f"these attempts ran under different conditions: {found}\n")
        return 2
    for model, checks, budget, thinking in conditions:
        told = f"model {model}, checks {checks}, thinking {thinking}, budget {budget} s"
        sys.stdout.write(told + "\n")
    sys.stdout.write(render(rows(records)) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
