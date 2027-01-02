"""The stored form of events: what an older build of Singletree has to be able to read."""

from __future__ import annotations

import json
from typing import Literal

import pytest
from pydantic import ValidationError

from singletree.events import ErrorInfo, Event, Features, Frozen, ModelFailed, SessionConfig, Usage
from singletree.replay.report import Divergence, difference

AWAY = ErrorInfo(kind="connection", message="away", retryable=True)
ORDINARY = ModelFailed(call_id="c1", error=AWAY)
OF_A_FALLBACK = ModelFailed(call_id="c1", error=AWAY, endpoint="backup")


class ModelFailedBefore(Frozen):
    """`model.failed` as a build from before `endpoint` knows it."""

    type: Literal["model.failed"]
    call_id: str
    error: ErrorInfo


def test_an_ordinary_failure_is_stored_as_an_older_build_reads_it() -> None:
    stored = ORDINARY.model_dump_json()

    assert set(json.loads(stored)) == {"type", "call_id", "error"}
    assert ModelFailedBefore.model_validate_json(stored).error == AWAY
    assert ModelFailed.model_validate_json(stored) == ORDINARY


def test_an_exported_event_leaves_the_unset_field_out_too() -> None:
    event = Event.model_validate(
        {"session_id": "s", "seq": 1, "ts": "2026-01-01T00:00:00Z", "data": ORDINARY.model_dump()}
    )

    assert "endpoint" not in json.loads(event.model_dump_json())["data"]
    assert Event.model_validate_json(event.model_dump_json()) == event


def test_a_log_that_holds_the_field_unset_means_the_same() -> None:
    explicit = ModelFailed.model_validate({**ORDINARY.model_dump(), "endpoint": None})

    assert explicit == ORDINARY
    assert difference(1, explicit, ORDINARY) is None
    assert difference(1, ORDINARY, explicit) is None


def test_what_a_failed_call_had_used_is_stored_and_not_compared() -> None:
    """It is an estimate of the run that made the log. A replay makes no call that is cut off."""
    cut_off = ORDINARY.model_copy(update={"usage": Usage(prompt_tokens=9, completion_tokens=2)})

    assert ModelFailed.model_validate_json(cut_off.model_dump_json()) == cut_off
    assert difference(1, cut_off, ORDINARY) is None


def test_the_fallback_a_failed_call_was_for_is_stored_and_compared() -> None:
    stored = OF_A_FALLBACK.model_dump_json()

    assert ModelFailed.model_validate_json(stored) == OF_A_FALLBACK
    with pytest.raises(ValidationError):  # only a session that used a fallback is lost to it
        ModelFailedBefore.model_validate_json(stored)
    differs = Divergence(1, "payload", "model.failed", "model.failed", ("endpoint",))
    assert difference(1, OF_A_FALLBACK, ORDINARY) == differs
    assert difference(1, ORDINARY, OF_A_FALLBACK) == differs


LATER = ("repeat_guard", "stall_hint", "full_listing", "named_files", "match_context")


def test_a_config_stored_before_the_later_switches_reads_them_as_off() -> None:
    older = SessionConfig.model_validate_json('{"features": {"stall_guard": false}}')

    assert older.features == Features(stall_guard=False, **dict.fromkeys(LATER, False))


def test_a_config_stored_now_or_asked_for_has_the_switches_it_was_given() -> None:
    stored = SessionConfig(features=Features(stall_hint=False))
    asked = SessionConfig.model_validate({"features": {"stall_guard": False}})

    assert set(LATER) <= set(json.loads(stored.model_dump_json())["features"])  # all written
    assert SessionConfig.model_validate_json(stored.model_dump_json()) == stored
    assert asked.features == Features(stall_guard=False)
    assert all(getattr(asked.features, name) for name in LATER)
