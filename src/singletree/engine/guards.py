"""Guards: notice when the model has stopped making progress, tell it once or twice, then stop.

Each guard reads the open run and returns nothing, a note to show the model
(`GuardIntervened`), or the error the run should end with (`ErrorInfo`).
"""

from __future__ import annotations

from collections.abc import Sequence

from pydantic import JsonValue

from singletree.events import ErrorInfo, Features, FilesProbed, GuardIntervened
from singletree.state import Action, OpenRun

_REPEATS = 3  # the same call with the same result this many times in a row
_ALTERNATIONS = 6  # A-B-A-B-A-B: two calls taking turns over this many steps
_FAILURES = 4  # failed tool calls in a row
_UNTAUGHT = 6  # calls in a row that each repeated an earlier call of the run, result and all
_STALL_NOTES = 2  # the next trigger after this many notes ends the run

_INVALID_NOTE_AT = 3  # consecutive steps whose calls were all invalid
_INVALID_END_AT = 6

_EMPTY_END_AT = 3  # consecutive steps with no calls and no usable text

NO_FINAL_ANSWER = ErrorInfo(
    kind="stalled",
    message=(
        "The model kept repeating itself, was asked for its final answer with no tools "
        "available, and did not give one."
    ),
)


def stall(
    run: OpenRun, features: Features, offered: Sequence[str]
) -> GuardIntervened | ErrorInfo | None:
    """With `final_on_stall` the last note before the run would end asks for the final answer
    and marks itself `final_only`: the model step after it is offered no tools. A small model
    that has done the work and keeps re-reading it rarely changes course on advice alone.

    With `stall_hint` any other note names the tools the model has not called in the run, of
    those it can use there (`offered`, in the order it is shown them). "Take a different
    approach" left a 2B model nothing to act on: in a loop of 85 model calls it never used `run`,
    `write_file` or `edit_file`."""
    finding = _stalled(run.actions)
    if finding is None:
        return None
    if run.stall_triggers >= _STALL_NOTES:
        return ErrorInfo(kind="stalled", message=finding)
    trigger = run.stall_triggers + 1
    if features.final_on_stall and trigger == _STALL_NOTES:
        return GuardIntervened(
            kind="stall",
            note=(
                f"{finding} You are repeating yourself. No tools are available in your next "
                "step. Give your final answer now: say what is done and what is not done."
            ),
            detail={"trigger": trigger, "final_only": True},
        )
    unused = [name for name in offered if name not in run.called] if features.stall_hint else []
    advice = (
        f"You have not used {_either(unused)} in this run yet."
        if unused
        else "Take a different approach."
    )
    return GuardIntervened(
        kind="stall",
        note=f"{finding} That is not making progress. {advice}",
        detail={"trigger": trigger},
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


def missing_files(probed: FilesProbed) -> GuardIntervened:
    """Name each file the request names that is not in the workspace, and where a file of that
    name is instead. The request may only mention a file, so the note asks for it conditionally;
    it is short because a small model reads it."""
    lines: list[str] = []
    for name in probed.missing:
        line = f"The request names `{name}`, and no file exists at that path in the workspace."
        elsewhere = probed.found.get(name, ())
        if len(elsewhere) == 1:
            line += f" A file of that name exists at `{elsewhere[0]}`."
        elif elsewhere:
            line += f" Files of that name exist at `{elsewhere[0]}` and `{elsewhere[1]}`."
        lines.append(line + " If the request asks for that file, create it now.")
    again = "Then give your final answer again."
    missing: list[JsonValue] = list(probed.missing)
    return GuardIntervened(
        kind="missing_file",
        note="\n".join(lines) + ("\n" if len(lines) > 1 else " ") + again,
        detail={"missing": missing},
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
    # Only marked with features.repeat_guard. A cycle of four reads slips past the rules above
    # for ever: with a 2B model, all 12 attempts in which a call gave the same result three
    # times or more, not in a row, failed.
    if len(actions) >= _UNTAUGHT and all(action.repeated for action in actions[-_UNTAUGHT:]):
        return (
            f"None of your last {_UNTAUGHT} tool calls gave anything new: each one repeated an "
            "earlier call and got the same result as before."
        )
    return None


def _either(names: Sequence[str]) -> str:
    quoted = [f"`{name}`" for name in names]
    return quoted[0] if len(quoted) == 1 else f"{', '.join(quoted[:-1])} or {quoted[-1]}"
