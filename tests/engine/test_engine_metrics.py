"""What the engine counts: tool calls by tool and by failure, and runs by how they ended."""

from __future__ import annotations

from collections.abc import Mapping

from engine_kit import Kit, call, standard_tools, step
from pydantic import JsonValue

from singletree.events import Check
from singletree.protocols import ToolContext, ToolOutput


def read(kit: Kit, name: str, **labels: str) -> float | None:
    return kit.metrics.registry.get_sample_value(f"singletree_{name}", labels)


async def test_a_tool_call_is_timed_and_a_failure_is_counted_by_its_kind() -> None:
    calls = 0

    async def second_time_lucky(args: Mapping[str, JsonValue], ctx: ToolContext) -> ToolOutput:
        nonlocal calls
        calls += 1
        kit.clock.elapsed += 2
        if calls == 1:
            raise ValueError("disk on fire")
        return ToolOutput(ok=True, output="text")

    script = [
        step(call("c1", "read_file", path="a.py")),
        step(call("c2", "read_file", path="b.py")),
        step(text="Done."),
    ]
    kit = await Kit(script, tools=standard_tools(read_file=second_time_lucky)).open()
    await kit.say("go")
    await kit.drive()

    assert read(kit, "tool_call_seconds_count", tool="read_file") == 2
    assert read(kit, "tool_call_seconds_sum", tool="read_file") == 4
    assert read(kit, "tool_failures_total", tool="read_file", kind="tool_crashed") == 1


async def test_runs_are_counted_by_status_and_by_what_their_checks_said() -> None:
    kit = await Kit([step(text="One."), step(text="Two.")]).open()
    await kit.say("go")
    await kit.drive()
    assert read(kit, "runs_total", status="completed", verified="none") == 1

    await kit.say("again", checks=[Check(name="tests", command="pytest")])
    await kit.drive()
    assert read(kit, "runs_total", status="completed", verified="true") == 1
    assert read(kit, "runs_total", status="completed", verified="none") == 1
