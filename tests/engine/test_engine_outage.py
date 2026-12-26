"""A model server that goes away for a while: how long a run waits for it, what the stream says
meanwhile, and the fallback a run turns to when the server stays away."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Mapping, Sequence
from datetime import timedelta

import pytest
from engine_kit import (
    SPECS,
    T0,
    Kit,
    ScriptedStep,
    call,
    quiet,
    running,
    standard_tools,
    step,
    then,
)
from pydantic import JsonValue

from singletree.config import EndpointConfig
from singletree.engine.decide import CallModel, Effect, decide
from singletree.events import (
    Appended,
    Budgets,
    BusItem,
    CancelRequested,
    Delta,
    ErrorInfo,
    ModelFailed,
    ModelRequested,
    RunCompleted,
)
from singletree.protocols import (
    Capabilities,
    DeltaSink,
    ModelClient,
    ModelError,
    ModelRequest,
    ModelResult,
    PreparedStep,
    Step,
    ToolContext,
    ToolOutput,
    TranscriptItem,
)
from singletree.scheduler import SlotScheduler
from singletree.testing import NullModelClient, ScriptedStepRunner, StaticModels

READ_A = call("r1", "read_file", path="a.py")
READ_B = call("r2", "read_file", path="b.py")


def away(transcript: Sequence[TranscriptItem]) -> Step:
    raise ModelError("connection", "The model server is unreachable", retryable=True)


class Unreachable(NullModelClient):
    async def capabilities(self) -> Capabilities:
        raise ModelError("connection", "The model server is unreachable", retryable=True)


class AsksTheClient(ScriptedStepRunner):
    """Has the step from the client of the endpoint that is called, as the real runner does."""

    def __init__(self) -> None:
        super().__init__(())

    async def execute(self, prepared: PreparedStep, client: ModelClient, **options: object) -> Step:
        result = await client.complete(prepared.request)
        return Step(text=result.text, finish_reason=result.finish_reason, usage=result.usage)


class Answers(NullModelClient):
    async def complete(
        self, request: ModelRequest, *, on_delta: DeltaSink | None = None
    ) -> ModelResult:
        return ModelResult(text="Done.")


def no_answer() -> ModelError:
    return ModelError("timeout", "The model server did not answer", retryable=True, hung=True)


class Hangs(NullModelClient):
    """Takes every call and answers none: each one ends when its time is up."""

    kit: Kit  # whose clock the calls use up

    def __init__(self, limit_s: float) -> None:
        super().__init__()
        self._limit_s = limit_s

    async def complete(
        self, request: ModelRequest, *, on_delta: DeltaSink | None = None
    ) -> ModelResult:
        await self.kit.pass_time(self._limit_s)
        raise no_answer()


async def with_a_hung_server(own: EndpointConfig) -> tuple[Kit, SlotScheduler]:
    """A session whose endpoint takes calls and answers none of them, and which has been sent a
    message. `backup` answers."""
    client = Hangs(own.first_token_limit_s)
    spare = endpoint("backup")
    registry = StaticModels({"default": (own, client), "backup": (spare, Answers())})
    scheduler = SlotScheduler([own, spare], registry, max_queue=8)
    kit = client.kit = await Kit(AsksTheClient(), models=registry, scheduler=scheduler).open()
    await kit.say("go")
    return kit, scheduler


def endpoint(name: str, *, fallback: str | None = None) -> EndpointConfig:
    return EndpointConfig(
        name=name,
        base_url="http://unused",
        model=f"{name}-model",
        retry_window_s=0,
        fallback=fallback,
    )


def with_fallback(
    default: ModelClient | None = None, backup: ModelClient | None = None
) -> StaticModels:
    """The endpoint `default`, which a run gives up for `backup` after three retries."""
    return StaticModels(
        {
            "default": (endpoint("default", fallback="backup"), default or NullModelClient()),
            "backup": (endpoint("backup"), backup or NullModelClient()),
        }
    )


async def driven(
    steps: Sequence[ScriptedStep], *messages: str, registry: StaticModels | None = None
) -> Kit:
    """A session that was sent these messages, one run each."""
    kit = await Kit(steps, models=registry).open()
    for text in messages:
        await kit.say(text)
        await kit.drive()
    return kit


async def ending(kit: Kit) -> tuple[str, str]:
    """How the last run ended: its status, and its answer or the kind of its error."""
    done = (await kit.of(RunCompleted))[-1]
    return done.status, done.final_text or (done.error.kind if done.error else "")


async def asked(kit: Kit) -> list[str]:
    """The endpoint of every model call that was requested."""
    return [request.endpoint for request in await kit.of(ModelRequested)]


async def take(items: AsyncIterator[BusItem], count: int) -> list[BusItem]:
    async with asyncio.timeout(1):
        return [await anext(items) for _ in range(count)]


# ---- the retry window


async def test_a_server_that_is_back_within_a_minute_does_not_end_the_run() -> None:
    kit = await driven([*[away] * 9, step(text="Here again.")], "go")

    assert kit.sleeps == [0.5, 1, 2, 4, 8, 10, 10, 10, 10]
    assert await ending(kit) == ("completed", "Here again.")


async def test_the_run_fails_for_the_servers_fault_when_the_window_has_passed() -> None:
    kit = await driven([away] * 11, "go")

    assert sum(kit.sleeps) == 65.5
    assert len(await kit.of(ModelFailed)) == 11
    assert await ending(kit) == ("failed", "connection")


async def test_a_run_does_not_wait_past_its_time_budget() -> None:
    kit = await Kit([away] * 5).open(quiet(budgets=Budgets(max_seconds=12)))
    await kit.say("go")
    await kit.drive()

    # 7.5 seconds are gone, and the next pause of 8 would end after the budget. The run fails
    # for what the user has to know: the server is away.
    assert kit.sleeps == [0.5, 1, 2, 4]
    assert await ending(kit) == ("failed", "connection")


def test_a_worker_that_takes_over_later_asks_the_server_before_it_gives_up() -> None:
    """The machine restarted during the outage. For how long nobody asked says nothing."""
    state = running()
    for number, after_s in enumerate((0, 20, 40, 59)):
        fault = ErrorInfo(kind="connection", message="away", retryable=True)
        state = then(state, ModelFailed(call_id=f"g{number}", error=fault), after_s=after_s)
    own = EndpointConfig(name="default", base_url="http://unused", model="test")

    later = decide(state, now=T0 + timedelta(minutes=10), specs=SPECS, endpoint=own)

    assert later == CallModel(backoff_s=0)


async def test_a_message_sent_during_a_pause_does_not_start_the_pause_again() -> None:
    pauses: list[float] = []

    async def interrupted(seconds: float) -> None:
        pauses.append(seconds)
        kit.clock.elapsed += seconds
        await kit.say("one more thing", delivery="next_step")

    kit = await Kit([away, step(text="Hello.")], sleep=interrupted).open()
    await kit.say("go")
    await kit.drive()

    assert pauses == [0.5]
    assert await ending(kit) == ("completed", "Hello.")


async def test_a_call_held_back_says_so_on_the_stream_until_it_is_made() -> None:
    held, release = asyncio.Event(), asyncio.Event()

    async def sleep(seconds: float) -> None:
        held.set()
        await release.wait()

    kit = await Kit([away, step(text="Hello.")], sleep=sleep).open()
    await kit.say("hi")

    async with kit.bus.subscribe(kit.session_id) as items:
        driving = asyncio.create_task(kit.drive())
        await asyncio.wait_for(held.wait(), 1)
        *_, retrying = await take(items, 5)
        assert isinstance(retrying, Delta)
        # What a reader is told who opens the stream only now.
        assert list(await kit.bus.inflight(kit.session_id)) == [retrying]
        release.set()
        await asyncio.wait_for(driving, 1)
        after = await take(items, 3)

    held_back = (await kit.of(ModelRequested))[1].call_id
    assert retrying == Delta(kind="status", call_id=held_back, text="retrying")
    assert after == [
        Delta(kind="status", call_id=held_back, text="started"),
        Appended(seq=7),
        Delta(kind="text", call_id=held_back, text="Hello."),
    ]
    assert list(await kit.bus.inflight(kit.session_id)) == []


async def test_a_cancel_ends_the_wait_for_the_server_at_once() -> None:
    held = asyncio.Event()

    async def sleep(seconds: float) -> None:
        held.set()
        await asyncio.Event().wait()

    kit = await Kit([away], sleep=sleep).open()
    await kit.say("hi")
    driving = asyncio.create_task(kit.drive())
    await asyncio.wait_for(held.wait(), 1)

    await kit.send(CancelRequested())
    await asyncio.wait_for(driving, 1)

    assert (await ending(kit))[0] == "cancelled"
    assert len(await kit.of(ModelRequested)) == 1
    assert list(await kit.bus.inflight(kit.session_id)) == []


# ---- a server that takes calls and does not answer

# With the defaults of an endpoint and of a run's budgets: 600 seconds a call, 1800 a run.
HUNG = EndpointConfig(name="default", base_url="http://unused", model="test")


async def test_a_server_that_hangs_is_given_up_for_the_fallback_with_time_left_to_work() -> None:
    kit, _ = await with_a_hung_server(HUNG.model_copy(update={"fallback": "backup"}))
    await kit.drive()

    assert await ending(kit) == ("completed", "Done.")
    assert await asked(kit) == ["default", "backup"]
    assert kit.clock.elapsed == 600


async def test_without_a_fallback_a_server_that_hangs_is_asked_again_once() -> None:
    kit, _ = await with_a_hung_server(HUNG)
    await kit.drive()

    assert await ending(kit) == ("failed", "timeout")
    assert kit.clock.elapsed == 1200.5


async def test_a_limit_on_the_first_token_finds_a_hang_sooner_and_allows_a_retry() -> None:
    own = HUNG.model_copy(update={"fallback": "backup", "first_token_timeout_s": 120})
    kit, _ = await with_a_hung_server(own)
    await kit.drive()

    assert await ending(kit) == ("completed", "Done.")
    assert await asked(kit) == ["default", "default", "backup"]
    assert kit.clock.elapsed == 240.5


def test_late_in_a_run_the_fallback_gets_the_time_that_another_hang_would_take() -> None:
    fault = ErrorInfo(kind="timeout", message="no answer", retryable=True)
    state = then(running(), ModelFailed(call_id="g1", error=fault), after_s=1600)
    own = HUNG.model_copy(update={"first_token_timeout_s": 120})
    backed = own.model_copy(update={"fallback": "backup"})

    def effect(endpoint: EndpointConfig) -> Effect:
        return decide(state, now=T0 + timedelta(seconds=1600), specs=SPECS, endpoint=endpoint)

    assert effect(own) == CallModel(backoff_s=0.5)
    assert effect(backed) == CallModel(fallback="backup")


@pytest.mark.parametrize(
    ("fallback", "called", "end", "after_s"),
    [
        ("backup", ["default", "backup"], ("completed", "Done."), 600),
        (None, ["default"] * 2, ("failed", "timeout"), 1200.5),
    ],
)
async def test_a_run_that_waits_behind_a_hung_call_learns_of_it_when_that_call_does(
    fallback: str | None, called: list[str], end: tuple[str, str], after_s: float
) -> None:
    """So it ends, or turns to the fallback, as early as a run that got a slot at once."""
    own = HUNG.model_copy(update={"fallback": fallback, "slots": 1})
    kit, scheduler = await with_a_hung_server(own)

    async with kit.bus.subscribe(kit.session_id) as items:
        with contextlib.suppress(ModelError):
            async with scheduler.lease(endpoint="default", session_id="other", tenant_id="t"):
                driving = asyncio.create_task(kit.drive())
                async with asyncio.timeout(1):
                    async for item in items:
                        if isinstance(item, Delta) and item.text == "queued":
                            break
                await kit.pass_time(600)
                raise no_answer()
        await asyncio.wait_for(driving, 1)

    assert await ending(kit) == end
    assert await asked(kit) == called
    assert kit.clock.elapsed == after_s


# ---- the fallback


async def test_a_run_goes_on_with_the_fallback_and_stays_with_it() -> None:
    registry = with_fallback()
    scheduler = SlotScheduler(
        [registry.get(name)[0] for name in registry.names()], registry, max_queue=8
    )
    script = [step(READ_A), *[away] * 4, step(READ_B), step(text="Done.")]
    kit = await Kit(script, models=registry, scheduler=scheduler).open()
    await kit.say("go")
    await kit.drive()

    assert await asked(kit) == ["default"] * 5 + ["backup"] * 2
    assert {(r.endpoint, r.model) for r in await kit.of(ModelRequested)} == {
        ("default", "default-model"),
        ("backup", "backup-model"),
    }
    assert kit.sleeps == [0.5, 1, 2]
    assert await ending(kit) == ("completed", "Done.")
    # Each call took a slot of the endpoint it went to.
    stats = scheduler.stats()
    assert [stats[name]["leases_granted"] for name in ("default", "backup")] == [5, 2]


async def test_the_next_run_tries_its_own_endpoint_once_before_the_fallback() -> None:
    script = [*[away] * 4, step(text="One."), away, step(text="Two.")]
    kit = await driven(script, "go", "again", registry=with_fallback())

    assert (await asked(kit))[5:] == ["default", "backup"]
    assert kit.sleeps == [0.5, 1, 2]  # all of them in the first run
    assert await ending(kit) == ("completed", "Two.")


async def test_an_endpoint_that_answers_again_gets_its_whole_window_back() -> None:
    script = [*[away] * 4, step(text="One."), step(text="Two."), away, step(text="Three.")]
    kit = await driven(script, "go", "again", "and again", registry=with_fallback())

    assert (await asked(kit))[4:] == ["backup", "default", "default", "default"]
    assert kit.sleeps == [0.5, 1, 2, 0.5]
    assert await ending(kit) == ("completed", "Three.")


async def test_a_fallback_that_is_away_too_has_its_own_window_and_then_the_run_fails() -> None:
    kit = await driven([away] * 8, "go", registry=with_fallback())

    assert await asked(kit) == ["default"] * 4 + ["backup"] * 4
    assert kit.sleeps == [0.5, 1, 2] * 2
    assert await ending(kit) == ("failed", "connection")


async def test_a_call_that_was_never_requested_names_the_fallback_it_was_for() -> None:
    """A server that cannot be probed gets no request, so nothing else in the log says it."""
    kit = await driven([], "go", registry=with_fallback(Unreachable(), Unreachable()))

    named = [failed.endpoint for failed in await kit.of(ModelFailed)]
    assert named == [None] * 4 + ["backup"] * 4
    assert await ending(kit) == ("failed", "connection")


async def test_a_run_whose_fallback_is_no_longer_configured_returns_to_its_own_endpoint() -> None:
    registry = with_fallback()

    async def reconfigured(args: Mapping[str, JsonValue], ctx: ToolContext) -> ToolOutput:
        del registry._entries["backup"]
        return ToolOutput(ok=True, output="contents")

    script = [*[away] * 4, step(READ_A), step(text="Done.")]
    kit = await Kit(script, models=registry, tools=standard_tools(read_file=reconfigured)).open()
    await kit.say("go")
    await kit.drive()

    assert (await asked(kit))[4:] == ["backup", "default"]
    assert await ending(kit) == ("completed", "Done.")
