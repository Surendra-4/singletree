"""Guards: notice when the model has stopped making progress, tell it once or twice, then stop.

Each guard reads the open run and returns nothing, a note to show the model
(`GuardIntervened`), or the error the run should end with (`ErrorInfo`).
"""

from __future__ import annotations

from collections.abc import Sequence

from singletree.events import ErrorInfo, GuardIntervened
from singletree.state import Action, OpenRun

_REPEATS = 3  # the same call with the same result this many times in a row
_ALTERNATIONS = 6  # A-B-A-B-A-B: two calls taking turns over this many steps
_FAILURES = 4  # failed tool calls in a row
_STALL_NOTES = 2  # the next trigger after this many notes ends the run

_INVALID_NOTE_AT = 3  # consecutive steps whose calls were all invalid
_INVALID_END_AT = 6

_EMPTY_END_AT = 3  # consecutive steps with no calls and no usable text


def stall(run: OpenRun) -> GuardIntervened | ErrorInfo | None:
    finding = _stalled(run.actions)
    if finding is None:
        return None
    if run.stall_triggers >= _STALL_NOTES:
        return ErrorInfo(kind="stalled", message=finding)
    return GuardIntervened(
        kind="stall",
        note=(
            f"{finding} That is not making progress. Do not repeat it: take a different "
            "step, or give your final answer if the task is done."
        ),
        detail={"trigger": run.stall_triggers + 1},
    )


def invalid_calls(run: OpenRun) -> GuardIntervened | ErrorInfo | None:
    streak = run.invalid_streak
    if streak >= _INVALID_END_AT:
        return ErrorInfo(
            kind="repair_limit",
            message=f"{streak} model steps in a row proposed only invalid tool calls.",
        )
    if streak >= _INVALID_NOTE_AT and not run.repair_noted:
        return GuardIntervened(
            kind="repair_limit",
            note=(
                f"Your last {streak} steps called tools in a way that cannot be run. Read the "
                "error on each result, use only the listed tools with their exact parameter "
                "names, and try again."
            ),
            detail={"streak": streak},
        )
    return None


def empty_output(run: OpenRun, problem: ErrorInfo | None) -> GuardIntervened | ErrorInfo:
    """For a last step that proposed no calls and gave no usable text. `problem` is why the
    output could not be read, when that is the reason."""
    if run.empty_streak >= _EMPTY_END_AT:
        return ErrorInfo(
            kind="unusable_output",
            message=f"The model gave no usable output {run.empty_streak} times in a row.",
        )
    # A reply that could not be read comes with its own advice, which depends on the action
    # protocol. Nothing is added to it: "answer in plain text" is wrong where JSON is expected.
    note = (
        f"Your last reply could not be used. {problem.message}"
        if problem is not None
        else "Your last reply was empty. Call a tool, or give your final answer."
    )
    return GuardIntervened(
        kind="empty_output",
        note=note,
        detail={"streak": run.empty_streak},
    )


def _stalled(actions: Sequence[Action]) -> str | None:
    signatures = [action.signature for action in actions]
    if len(signatures) >= _REPEATS and len(set(signatures[-_REPEATS:])) == 1:
        return f"You ran {actions[-1].description} {_REPEATS} times in a row with the same result."
    window = signatures[-_ALTERNATIONS:]
    if (
        len(window) == _ALTERNATIONS
        and window[0] != window[1]
        and all(signature == window[i % 2] for i, signature in enumerate(window))
    ):
        first, second = actions[-2].description, actions[-1].description
        return f"You keep switching between {first} and {second} with the same results."
    if len(actions) >= _FAILURES and not any(action.ok for action in actions[-_FAILURES:]):
        return f"Your last {_FAILURES} tool calls failed."
    return None
