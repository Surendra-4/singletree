"""The deployment's upper bounds on what a session's budgets and a message's checks may ask for,
and on how many checks one message may bring.

`events.py` says what a budget is. How large one may be is the operator's choice (`Limits`), so
it is checked here, where requests come in, and never by the schema of the log.

A value the client wrote that is over its bound is refused. A value the client left out is the
schema's default, and where the operator set a bound below that default the bound is used
instead: a low bound must not turn every plain request into an error.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import NamedTuple

from singletree.config import Limits
from singletree.events import Budgets, Check, Event, SessionConfig, UserMessage
from singletree.server.errors import invalid


class _Asked(NamedTuple):
    field: str  # as the error names it, e.g. config.budgets.max_steps
    value: int | float
    bound: int | float
    written: bool  # the client gave the value; else it is the schema's default
    counted: str = ""  # what `value` is the number of, where the field is a list

    @property
    def over(self) -> bool:
        return self.value > self.bound

    @property
    def refusal(self) -> str:
        asked = f"{self.counted} are" if self.counted else "is"
        return (
            f"{self.field}: {_shown(self.value)} {asked} over this server's limit of "
            f"{_shown(self.bound)}"
        )


def bounded_budgets(budgets: Budgets, limits: Limits) -> Budgets:
    """`budgets` within the deployment's bounds, or 422 naming each field written over its
    bound. Check rounds have no bound of their own: every round costs a model step, and steps
    are bounded."""
    asked = _budget_fields(budgets, limits)
    _refuse(asked.values(), defaults_too=False)
    lowered = {name: each.bound for name, each in asked.items() if each.over}
    return budgets.model_copy(update=lowered) if lowered else budgets


def bounded_checks(checks: Sequence[Check], limits: Limits) -> tuple[Check, ...]:
    """A message's checks with their timeouts within the deployment's bound, or 422. A
    message with more checks than one may bring is refused for that alone."""
    _refuse([_check_count("body", checks, limits)], defaults_too=False)
    asked = _check_fields("body", checks, limits)
    _refuse(asked, defaults_too=False)
    return tuple(
        check.model_copy(update={"timeout_s": each.bound}) if each.over else check
        for check, each in zip(checks, asked, strict=True)
    )


def refuse_log_over(config: SessionConfig, events: Iterable[Event], limits: Limits) -> None:
    """The same bounds for a log that arrives whole (an import), whose settings are otherwise
    taken as written: 422 for a budget, or a check of a message in it, that is over its bound.
    Nothing is lowered here, because a log is stored as it came."""
    asked = list(_budget_fields(config.budgets, limits).values())
    for event in events:
        if isinstance(event.data, UserMessage):
            where, checks = f"event {event.seq}", event.data.checks
            count = _check_count(where, checks, limits)
            asked += [count] if count.over else _check_fields(where, checks, limits)
    _refuse(asked, defaults_too=True)


def _budget_fields(budgets: Budgets, limits: Limits) -> dict[str, _Asked]:
    """By the name of the `Budgets` field."""
    bounds: dict[str, tuple[int | float, int | float]] = {
        "max_steps": (budgets.max_steps, limits.max_steps),
        "max_tokens": (budgets.max_tokens, limits.max_tokens),
        "max_seconds": (budgets.max_seconds, limits.max_run_seconds),
        "tool_timeout_s": (budgets.tool_timeout_s, limits.max_tool_timeout_s),
        "max_tool_output_chars": (budgets.max_tool_output_chars, limits.max_tool_output_chars),
        "max_subagent_steps": (budgets.max_subagent_steps, limits.max_subagent_steps),
    }
    return {
        name: _Asked(f"config.budgets.{name}", value, bound, name in budgets.model_fields_set)
        for name, (value, bound) in bounds.items()
    }


def _check_count(where: str, checks: Sequence[Check], limits: Limits) -> _Asked:
    """How many checks a message brings. Every one of them is something the client wrote."""
    return _Asked(
        f"{where}.checks", len(checks), limits.max_checks_per_message, True, counted="checks"
    )


def _check_fields(where: str, checks: Sequence[Check], limits: Limits) -> list[_Asked]:
    """One per check, in the order of `checks`."""
    return [
        _Asked(
            f"{where}.checks.{index}.timeout_s",
            check.timeout_s,
            limits.max_check_timeout_s,
            "timeout_s" in check.model_fields_set,
        )
        for index, check in enumerate(checks)
    ]


def _refuse(asked: Iterable[_Asked], *, defaults_too: bool) -> None:
    """Raise 422 for the values over their bound that the client wrote, or for all of them."""
    refused = [each for each in asked if each.over and (each.written or defaults_too)]
    if refused:
        raise invalid("; ".join(each.refusal for each in refused))


def _shown(number: int | float) -> str:
    return str(number) if isinstance(number, int) else f"{number:g}"
