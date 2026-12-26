"""The tokens of model calls that end without a result count as used, as far as they are known."""

from __future__ import annotations

import asyncio
import contextlib
import math
from collections.abc import AsyncIterator
from datetime import date

import pytest
from engine_kit import Kit, models

from singletree.events import CancelRequested, ModelRequested, RunCompleted, Usage
from singletree.protocols import (
    DeltaSink,
    ModelClient,
    ModelError,
    ModelRequest,
    ModelResult,
    PreparedStep,
    QueueNotice,
    SlotLease,
    Step,
    TenantUsage,
)
from singletree.testing import ImmediateScheduler, NullModelClient, ScriptedStepRunner

ANSWER = "word " * 7  # 35 characters: ten tokens at the 3.5 a session starts with


class AsksTheClient(ScriptedStepRunner):
    """A StepRunner whose steps are what the client answers."""

    def __init__(self) -> None:
        super().__init__(())

    async def execute(  # type: ignore[override]  # the rest of the arguments is of no use here
        self,
        prepared: PreparedStep,
        client: ModelClient,
        *,
        on_delta: DeltaSink | None = None,
        **_: object,
    ) -> Step:
        result = await client.complete(prepared.request, on_delta=on_delta)
        return Step(text=result.text, usage=result.usage)


class ShowsNothing(AsksTheClient):
    """As the real one does with a tool call that is written as JSON: its arguments are part of
    the answer, and nobody is shown them while they arrive."""

    async def execute(  # type: ignore[override]  # the rest of the arguments is of no use here
        self, prepared: PreparedStep, client: ModelClient, **_: object
    ) -> Step:
        return await super().execute(prepared, client)


class Faulty(NullModelClient):
    """A model server whose first `faults` calls break off after `said`; the next one answers."""

    def __init__(self, said: str, *, faults: int = 1, retryable: bool = False) -> None:
        super().__init__()
        self._said = said
        self._faults = faults
        self._retryable = retryable

    async def complete(
        self, request: ModelRequest, *, on_delta: DeltaSink | None = None
    ) -> ModelResult:
        if self._faults == 0:
            return ModelResult(text="ok", usage=Usage(prompt_tokens=100, completion_tokens=1))
        self._faults -= 1
        assert on_delta is not None
        if self._said:
            await on_delta("text", self._said)
        raise ModelError("connection", "the stream broke off", retryable=self._retryable)


async def used(kit: Kit) -> TenantUsage:
    session = await kit.store.get_session(kit.session_id)
    assert session is not None
    return await kit.store.read_usage(session.tenant_id, since=date.min, until=date.max)


async def prompts(kit: Kit) -> list[int]:
    return [requested.est_prompt_tokens for requested in await kit.of(ModelRequested)]


@pytest.mark.parametrize("steps", [AsksTheClient, ShowsNothing])
async def test_a_call_that_broke_off_in_its_answer_counts_what_it_had_used(
    steps: type[AsksTheClient],
) -> None:
    kit = await Kit(steps(), models=models(client=Faulty(ANSWER))).open()
    await kit.say("go")

    await kit.drive()

    (run,) = await kit.of(RunCompleted)
    assert run.status == "failed"
    (prompt,) = await prompts(kit)
    spent = await used(kit)
    assert (spent.prompt_tokens, spent.completion_tokens) == (prompt, 10)
    assert prompt > 0


async def test_every_broken_call_counts_and_so_does_the_one_that_answers() -> None:
    client = Faulty(ANSWER, faults=2, retryable=True)
    kit = await Kit(AsksTheClient(), models=models(client=client)).open()
    await kit.say("go")

    await kit.drive()

    (run,) = await kit.of(RunCompleted)
    assert run.status == "completed"
    first, second, _ = await prompts(kit)
    spent = await used(kit)
    assert (spent.prompt_tokens, spent.completion_tokens) == (first + second + 100, 21)


async def test_a_call_that_the_server_did_not_begin_to_answer_counts_nothing() -> None:
    """It refused the connection, or was not there. Nothing says that it read the prompt."""
    kit = await Kit(AsksTheClient(), models=models(client=Faulty(""))).open()
    await kit.say("go")

    await kit.drive()

    spent = await used(kit)
    assert (spent.prompt_tokens, spent.completion_tokens) == (0, 0)


class Talking(NullModelClient):
    """Says something and then goes on for ever."""

    def __init__(self) -> None:
        super().__init__()
        self.said = asyncio.Event()

    async def complete(
        self, request: ModelRequest, *, on_delta: DeltaSink | None = None
    ) -> ModelResult:
        assert on_delta is not None
        await on_delta("reasoning", ANSWER)
        await on_delta("text", ANSWER)
        self.said.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")


async def test_a_call_cancelled_in_its_answer_counts_its_prompt_and_what_it_had_said() -> None:
    client = Talking()
    kit = await Kit(AsksTheClient(), models=models(client=client)).open()
    await kit.say("go")
    drive = asyncio.create_task(kit.drive())
    await client.said.wait()

    await kit.send(CancelRequested())
    await drive

    (prompt,) = await prompts(kit)
    spent = await used(kit)
    assert (spent.prompt_tokens, spent.completion_tokens) == (prompt, math.ceil(70 / 3.5))


class NoSlot(ImmediateScheduler):
    def __init__(self) -> None:
        self.asked = asyncio.Event()

    @contextlib.asynccontextmanager
    async def lease(
        self,
        *,
        endpoint: str,
        session_id: str,
        tenant_id: str,
        on_queued: QueueNotice | None = None,
    ) -> AsyncIterator[SlotLease]:
        self.asked.set()
        await asyncio.Event().wait()
        yield SlotLease(slot_id=0, queue_ms=0)


async def test_a_call_cancelled_while_it_waits_for_a_slot_counts_nothing() -> None:
    scheduler = NoSlot()
    kit = await Kit(AsksTheClient(), models=models(client=Talking()), scheduler=scheduler).open()
    await kit.say("go")
    drive = asyncio.create_task(kit.drive())
    await scheduler.asked.wait()

    await kit.send(CancelRequested())
    await drive

    spent = await used(kit)
    assert (spent.runs, spent.prompt_tokens, spent.completion_tokens) == (1, 0, 0)
