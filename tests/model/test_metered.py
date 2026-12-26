"""Every completion is counted by its outcome, and timed when it came to an end."""

from __future__ import annotations

import asyncio

import pytest

from singletree.events import Usage
from singletree.metrics import Metrics
from singletree.model.metered import MeteredClient
from singletree.protocols import DeltaSink, ModelError, ModelRequest, ModelResult
from singletree.testing import NullModelClient

REQUEST = ModelRequest(model="tiny", messages=())


class Answers(NullModelClient):
    def __init__(self, answer: ModelResult | BaseException) -> None:
        super().__init__()
        self._answer = answer

    async def complete(
        self, request: ModelRequest, *, on_delta: DeltaSink | None = None
    ) -> ModelResult:
        if isinstance(self._answer, BaseException):
            raise self._answer
        return self._answer


def test_the_outcomes_that_tell_a_hang_are_there_before_the_first_call() -> None:
    metrics = Metrics()
    MeteredClient(NullModelClient(), "local", metrics)

    for outcome in ("ok", "timeout"):
        labels = {"endpoint": "local", "outcome": outcome}
        assert metrics.registry.get_sample_value("singletree_model_calls_total", labels) == 0


async def test_a_completed_call_is_timed_and_its_tokens_are_counted() -> None:
    metrics = Metrics()
    result = ModelResult(
        usage=Usage(prompt_tokens=400, completion_tokens=30, cached_tokens=390),
        ttft_ms=250,
        total_ms=1500,
    )

    assert await MeteredClient(Answers(result), "local", metrics).complete(REQUEST) is result

    read = metrics.registry.get_sample_value
    local = {"endpoint": "local"}
    assert read("singletree_model_calls_total", local | {"outcome": "ok"}) == 1
    assert read("singletree_model_call_seconds_sum", local) == 1.5
    assert read("singletree_model_first_token_seconds_sum", local) == 0.25
    assert read("singletree_model_tokens_total", local | {"direction": "in"}) == 400
    assert read("singletree_model_tokens_total", local | {"direction": "out"}) == 30


@pytest.mark.parametrize(
    ("failure", "outcome"),
    [
        (ModelError("timeout", "too slow", retryable=True), "timeout"),
        (asyncio.CancelledError(), "cancelled"),
        (RuntimeError("a bug"), "crashed"),
    ],
)
async def test_a_call_that_did_not_complete_is_counted_by_what_ended_it_and_not_timed(
    failure: BaseException, outcome: str
) -> None:
    metrics = Metrics()

    with pytest.raises(type(failure)):
        await MeteredClient(Answers(failure), "local", metrics).complete(REQUEST)

    read = metrics.registry.get_sample_value
    labels = {"endpoint": "local", "outcome": outcome}
    assert read("singletree_model_calls_total", labels) == 1
    assert read("singletree_model_call_seconds_count", {"endpoint": "local"}) is None
