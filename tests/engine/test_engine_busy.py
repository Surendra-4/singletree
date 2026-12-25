"""A tool call or a check that finds every sandbox in use waits and tries again; the model is
told nothing of the wait, and a call that waited too long fails as it does for any outage."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping

import pytest
from engine_kit import FakeSandbox, Kit, call, standard_tools, step
from pydantic import JsonValue

from singletree.engine.busy import BUSY_WAITS_S
from singletree.events import (
    Budgets,
    CancelRequested,
    Check,
    CheckCompleted,
    Features,
    RunCompleted,
    SessionConfig,
    ToolCompleted,
    ToolStarted,
)
from singletree.protocols import ExecResult, SandboxBusy, ToolContext, ToolOutcome, ToolOutput

OPENING = ["session.created", "user.message", "run.started", "message.delivered"]
MODEL_STEP = ["model.requested", "model.completed"]


class CrowdedSandbox(FakeSandbox):
    """Refuses its next `busy` operations the way a provider without room does: before
    anything runs."""

    def __init__(self, busy: int = 0) -> None:
        super().__init__()
        self.busy = busy
        self.refused = 0

    async def exec(
        self,
        command: str,
        *,
        timeout_s: float,
        cwd: str = ".",
        stdin: bytes | None = None,
        max_output_chars: int = 65_536,
    ) -> ExecResult:
        if self.busy > 0:
            self.busy -= 1
            self.refused += 1
            raise SandboxBusy
        return await super().exec(command, timeout_s=timeout_s, max_output_chars=max_output_chars)


async def in_sandbox(args: Mapping[str, JsonValue], ctx: ToolContext) -> ToolOutput:
    """A tool that does its work with one command in the sandbox."""
    result = await ctx.sandbox.exec(str(args["command"]), timeout_s=ctx.budgets.tool_timeout_s)
    return ToolOutput(ok=True, output=f"exit code {result.exit_code}")


async def reads_in_sandbox(args: Mapping[str, JsonValue], ctx: ToolContext) -> ToolOutput:
    await ctx.sandbox.exec(f"cat {args['path']}", timeout_s=ctx.budgets.tool_timeout_s)
    return ToolOutput(ok=True, output="contents")


class Held:
    """A pause that lasts until the test ends it or the wait is cancelled."""

    def __init__(self) -> None:
        self.begun = asyncio.Event()
        self.cancelled = 0

    async def __call__(self, seconds: float) -> None:
        self.begun.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelled += 1
            raise


NO_SNAPSHOTS = SessionConfig(features=Features(env_brief=False, snapshots=False))
MAKE = step(call("c1", "run", command="make"))


async def test_a_call_that_finds_the_sandbox_busy_waits_and_then_runs_once() -> None:
    sandbox = CrowdedSandbox(busy=3)
    kit = await Kit(
        [MAKE, step(text="Built.")], tools=standard_tools(run=in_sandbox), sandbox=sandbox
    ).open(NO_SNAPSHOTS)
    await kit.say("build it")

    await kit.drive()

    assert kit.sleeps == [1, 2, 4]
    assert sandbox.commands == ["make"]
    # The log holds what it holds for a call that ran at once: nothing records the wait.
    assert await kit.types() == [
        *OPENING,
        *MODEL_STEP,
        "tool.requested",
        "tool.started",
        "tool.completed",
        *MODEL_STEP,
        "run.completed",
    ]
    assert await kit.of(ToolStarted) == [ToolStarted(call_id="c1", attempt=1)]
    assert kit.steps.transcripts[1][-1] == ToolOutcome(
        call_id="c1", name="run", ok=True, output="exit code 0"
    )


async def test_a_sandbox_that_stays_busy_fails_the_call_after_a_minute_as_an_outage() -> None:
    sandbox = CrowdedSandbox(busy=1000)
    kit = await Kit(
        [MAKE, step(text="The sandbox is not available.")],
        tools=standard_tools(run=in_sandbox),
        sandbox=sandbox,
    ).open(NO_SNAPSHOTS)
    await kit.say("build it")

    await kit.drive()

    assert kit.sleeps == list(BUSY_WAITS_S)
    assert sum(kit.sleeps) == 60
    assert (sandbox.refused, sandbox.commands) == (len(BUSY_WAITS_S) + 1, [])
    (failed,) = await kit.of(ToolCompleted)
    assert failed.error is not None
    assert (failed.ok, failed.error.kind) == (False, "sandbox_unavailable")
    assert "fault of the server" in failed.error.message
    assert (await kit.of(RunCompleted))[-1].status == "completed"


async def test_a_cancel_ends_the_wait_at_once() -> None:
    sandbox, pause = CrowdedSandbox(busy=1000), Held()
    kit = await Kit(
        [MAKE], tools=standard_tools(run=in_sandbox), sandbox=sandbox, sleep=pause
    ).open(NO_SNAPSHOTS)
    await kit.say("build it")
    driving = asyncio.create_task(kit.drive())
    await pause.begun.wait()

    await kit.send(CancelRequested())
    await asyncio.wait_for(driving, 1)

    assert pause.cancelled == 1
    assert (sandbox.refused, sandbox.commands) == (1, [])
    (closed,) = await kit.of(ToolCompleted)
    assert closed.error is not None
    assert closed.error.kind == "cancelled"
    assert (await kit.of(RunCompleted))[-1].status == "cancelled"


async def crash_while_waiting(kit: Kit, pause: Held) -> None:
    """Drive as worker w1 until the call waits for a sandbox, then let the worker die."""
    await kit.store.claim("w1", lease_s=30)
    crashing = asyncio.create_task(kit.engine.drive(kit.session_id, worker_id="w1"))
    await pause.begun.wait()
    crashing.cancel()
    with pytest.raises(asyncio.CancelledError):
        await crashing
    kit.clock.elapsed += 60  # its lease runs out


async def test_a_crash_while_a_repeatable_call_waits_is_resumed_and_the_call_runs_once() -> None:
    sandbox, pause = CrowdedSandbox(busy=1000), Held()
    script = [step(call("c1", "read_file", path="a.py")), step(text="Read it.")]
    kit = await Kit(
        script, tools=standard_tools(read_file=reads_in_sandbox), sandbox=sandbox, sleep=pause
    ).open(NO_SNAPSHOTS)
    await kit.say("read it")
    await crash_while_waiting(kit, pause)
    assert await kit.of(ToolStarted) == [ToolStarted(call_id="c1", attempt=1)]

    sandbox.busy = 0  # a command somewhere has ended
    await kit.drive("w2")

    assert [started.attempt for started in await kit.of(ToolStarted)] == [1, 2]
    assert sandbox.commands == ["cat a.py"]
    assert [(c.call_id, c.ok) for c in await kit.of(ToolCompleted)] == [("c1", True)]
    assert (await kit.of(RunCompleted))[-1].status == "completed"


async def test_a_crash_while_a_call_that_cannot_be_repeated_waits_closes_it_unrun() -> None:
    """The log says that the call was started and does not say how far it got, so the worker
    that resumes cannot know that it was only waiting. It does what it does for any such call:
    it does not run it and tells the model to look before trying again."""
    sandbox, pause = CrowdedSandbox(busy=1000), Held()
    kit = await Kit(
        [MAKE, step(text="I will look at what happened.")],
        tools=standard_tools(run=in_sandbox),
        sandbox=sandbox,
        sleep=pause,
    ).open(NO_SNAPSHOTS)
    await kit.say("build it")
    await crash_while_waiting(kit, pause)

    sandbox.busy = 0
    await kit.drive("w2")

    assert await kit.of(ToolStarted) == [ToolStarted(call_id="c1", attempt=1)]
    assert sandbox.commands == []
    (closed,) = await kit.of(ToolCompleted)
    assert closed.error is not None
    assert closed.error.kind == "interrupted"
    assert (await kit.of(RunCompleted))[-1].status == "completed"


async def test_only_the_operation_that_was_refused_is_tried_again() -> None:
    """A command that ran is not run a second time because a later step of its tool had to
    wait: saving a long output, say."""
    sandbox = CrowdedSandbox()

    async def build_and_save(args: Mapping[str, JsonValue], ctx: ToolContext) -> ToolOutput:
        await ctx.sandbox.exec("make", timeout_s=5)
        sandbox.busy = 2  # the place was given away meanwhile
        await ctx.sandbox.exec("save the output", timeout_s=5)
        return ToolOutput(ok=True, output="built")

    kit = await Kit(
        [MAKE, step(text="Built.")], tools=standard_tools(run=build_and_save), sandbox=sandbox
    ).open(NO_SNAPSHOTS)
    await kit.say("build it")

    await kit.drive()

    assert sandbox.commands == ["make", "save the output"]
    assert kit.sleeps == [1, 2]
    assert [(c.call_id, c.ok) for c in await kit.of(ToolCompleted)] == [("c1", True)]


async def test_the_pauses_of_one_call_add_up_over_its_operations() -> None:
    sandbox = CrowdedSandbox()

    async def two_steps(args: Mapping[str, JsonValue], ctx: ToolContext) -> ToolOutput:
        sandbox.busy = 4
        await ctx.sandbox.exec("first", timeout_s=5)
        sandbox.busy = 1000
        await ctx.sandbox.exec("second", timeout_s=5)
        raise AssertionError("the second operation never got a place")

    kit = await Kit(
        [MAKE, step(text="The sandbox is not available.")],
        tools=standard_tools(run=two_steps),
        sandbox=sandbox,
    ).open(NO_SNAPSHOTS)
    await kit.say("build it")

    await kit.drive()

    assert kit.sleeps == list(BUSY_WAITS_S)
    assert sandbox.commands == ["first"]
    (failed,) = await kit.of(ToolCompleted)
    assert failed.error is not None
    assert failed.error.kind == "sandbox_unavailable"


async def test_the_time_spent_waiting_is_not_held_against_the_tool() -> None:
    """The engine stops a tool that runs past its timeout. A pause for a sandbox moves that
    deadline: here the pause and the command together take longer than the timeout."""

    async def short_pause(seconds: float) -> None:
        await asyncio.sleep(0.04)

    async def slow(args: Mapping[str, JsonValue], ctx: ToolContext) -> ToolOutput:
        await ctx.sandbox.exec("make", timeout_s=5)
        await asyncio.sleep(0.04)
        return ToolOutput(ok=True, output="built")

    config = SessionConfig(
        features=Features(env_brief=False, snapshots=False), budgets=Budgets(tool_timeout_s=0.06)
    )
    kit = await Kit(
        [MAKE, step(text="Built.")],
        tools=standard_tools(run=slow),
        sandbox=CrowdedSandbox(busy=1),
        sleep=short_pause,
    ).open(config)
    await kit.say("build it")

    await kit.drive()

    assert [(c.ok, c.output) for c in await kit.of(ToolCompleted)] == [(True, "built")]


async def test_a_completion_check_waits_for_a_sandbox_too() -> None:
    tests = Check(name="tests", command="pytest -q")
    sandbox = CrowdedSandbox(busy=2)
    kit = await Kit([step(text="Done.")], sandbox=sandbox).open(NO_SNAPSHOTS)
    await kit.say("finish", checks=[tests])

    await kit.drive()

    assert kit.sleeps == [1, 2]
    assert sandbox.commands == ["pytest -q"]
    assert [(check.name, check.ok) for check in await kit.of(CheckCompleted)] == [("tests", True)]
    done = (await kit.of(RunCompleted))[-1]
    assert (done.status, done.verified) == ("completed", True)
