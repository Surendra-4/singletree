"""What a session is offered beyond the built-in tools: recorded in its log before a run's first
model call, and taken from there by whoever drives it."""

from __future__ import annotations

import dataclasses

from engine_kit import FakeTool, Kit, call, quiet, step

from singletree.events import (
    ApprovalResolved,
    Features,
    SessionConfig,
    ToolCompleted,
    ToolsOffered,
    WorkspaceSnapshotted,
)
from singletree.tools.base import BuiltinRegistry
from singletree.tools.delegate import DELEGATE

BUILTIN = ("read_file", "run")
ASKS = {"delegate": "subagents", "web_fetch": "web", "remember": "memory"}


def server(*added: str) -> BuiltinRegistry:
    """A server with two built-in tools and, of the three others, those named."""
    registry = BuiltinRegistry([FakeTool("read_file"), FakeTool("run", mutating=True)])
    for name in added:
        tool = DELEGATE if name == "delegate" else FakeTool(name, mutating=name == "remember")
        registry.add(
            [tool], lambda config, switch=ASKS[name]: bool(getattr(config.features, switch))
        )
    return registry


def asking(**fields: object) -> SessionConfig:
    """A session that asks for all three."""
    return quiet(Features(env_brief=False, web=True, memory=True, subagents=True), **fields)


def taken_over(kit: Kit, tools: BuiltinRegistry) -> None:
    """The drives from here on are made by a process that has these tools."""
    kit.engine._deps = dataclasses.replace(kit.engine._deps, tools=tools)


async def records(kit: Kit) -> list[list[str]]:
    return [[spec.name for spec in record.tools] for record in await kit.of(ToolsOffered)]


async def test_every_added_tool_is_recorded_before_the_first_model_call_and_offered() -> None:
    added = ("delegate", "web_fetch", "remember")
    kit = await Kit([step(text="one"), step(text="two")], tools=server(*added)).open(asking())

    await kit.say("hello")
    await kit.drive()
    await kit.say("again")
    await kit.drive()

    types = await kit.types()
    assert types.index("tools.offered") < types.index("model.requested")
    assert await records(kit) == [list(added)]  # the second run was offered the same
    assert kit.steps.offered == [(*BUILTIN, *added)] * 2


async def test_a_session_offered_the_built_in_tools_alone_has_no_record_of_an_offer() -> None:
    tools = server("delegate", "web_fetch", "remember")
    kit = await Kit([step(text="one")], tools=tools).open(quiet())

    await kit.say("hello")
    await kit.drive()

    assert "tools.offered" not in await kit.types()
    assert kit.steps.offered == [BUILTIN]


async def test_a_session_that_names_its_tools_is_offered_those_of_the_added_ones_too() -> None:
    tools = server("delegate", "web_fetch", "remember")
    kit = await Kit([step(text="one")], tools=tools).open(asking(tools=("run", "remember")))

    await kit.say("hello")
    await kit.drive()

    assert await records(kit) == [["remember"]]
    assert kit.steps.offered == [("run", "remember")]


async def test_a_server_that_changes_between_two_runs_records_what_it_offers_now() -> None:
    script = [step(text=str(number)) for number in range(4)]
    kit = await Kit(script, tools=server("web_fetch", "remember")).open(asking())

    for tools in (None, server("remember"), server(), None):
        if tools is not None:
            taken_over(kit, tools)
        await kit.say("go on")
        await kit.drive()

    assert await records(kit) == [["web_fetch", "remember"], ["remember"], []]
    assert kit.steps.offered == [
        (*BUILTIN, "web_fetch", "remember"),
        (*BUILTIN, "remember"),
        BUILTIN,
        BUILTIN,
    ]


async def test_a_run_that_is_open_goes_by_its_log_in_a_process_that_has_other_tools() -> None:
    script = [step(call("c1", "remember", text="x")), step(text="done")]
    kit = await Kit(script, tools=server("remember")).open(asking(permission_mode="ask"))
    await kit.say("go")
    await kit.drive()

    taken_over(kit, server("web_fetch"))
    await kit.send(ApprovalResolved(call_id="c1", decision="allow"))
    await kit.drive()

    assert await records(kit) == [["remember"]]
    assert kit.steps.offered == [(*BUILTIN, "remember")] * 2
    (result,) = await kit.of(ToolCompleted)
    assert result.output == "remember is not offered any more, so it was not run. Go on without it."
    assert not await kit.of(WorkspaceSnapshotted)  # by the log it is none of the built-in ones


async def test_a_sub_agent_is_offered_what_its_parents_run_was() -> None:
    script = [step(call("d1", "delegate", task="look")), step(text="found"), step(text="done")]
    kit = await Kit(script, tools=server("delegate", "remember")).open(asking())

    await kit.say("go")
    await kit.drive()

    assert await records(kit) == [["delegate", "remember"]]  # none is written for a delegation
    assert kit.steps.offered == [(*BUILTIN, "delegate", "remember")] * 3
    (result,) = await kit.of(ToolCompleted)
    assert (result.ok, result.output) == (True, "found")
