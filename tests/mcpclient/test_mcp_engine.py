"""MCP tools in real runs: the scripted model, the real engine and a real server process."""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path

from mcp_kit import eventually, stdio, using

from singletree.config import EndpointConfig, McpServerConfig, SandboxConfig, ServerConfig
from singletree.events import (
    Event,
    ModelRequested,
    RunCompleted,
    SessionConfig,
    ToolCompleted,
    ToolRequested,
    ToolsOffered,
    UserMessage,
    WorkspaceSnapshotted,
)
from singletree.replay import replay
from singletree.runtime import Runtime, build_runtime
from singletree.server.history import fork_point
from singletree.state import fold, offered_specs

WORKER = "test"
NOTE = "!tool demo_note {}"
ECHO = '!tool demo_echo {"text": "hi"}'


@dataclass
class Session:
    runtime: Runtime
    id: str
    sent: int = 0

    async def run(self, text: str) -> list[Event]:
        self.sent += 1
        message = UserMessage(message_id=f"m{self.sent}", text=text)
        await self.runtime.store.append(self.id, [message], wake=True)
        await self.runtime.store.claim(WORKER, lease_s=600)
        await self.runtime.engine.drive(self.id, worker_id=WORKER)
        return await self.runtime.store.read(self.id)


@contextlib.asynccontextmanager
async def session(
    directory: Path, *servers: McpServerConfig, config: SessionConfig | None = None
) -> AsyncIterator[Session]:
    scripted = EndpointConfig(
        name="default", base_url="http://unused", model="scripted", backend="scripted"
    )
    runtime = await build_runtime(
        ServerConfig(
            database_url="memory://",
            endpoints=(scripted,),
            sandbox=SandboxConfig(driver="unsafe-process", root=directory / "workspaces"),
            mcp=servers,
        )
    )
    try:
        tenant = await runtime.store.create_tenant("first")
        made = await runtime.store.create_session(tenant.id, config or using("demo"))
        yield Session(runtime, made.id)
    finally:
        await runtime.close()


def of[T](events: list[Event], kind: type[T]) -> list[T]:
    return [event.data for event in events if isinstance(event.data, kind)]


async def test_a_run_records_what_is_offered_calls_it_and_replays_without_the_server(
    tmp_path: Path,
) -> None:
    async with session(tmp_path, stdio()) as demo:
        await demo.run(ECHO)
        events = await demo.run(NOTE)
        forked = fork_point(events, len(events), demo.runtime.tools)

    kinds = [event.data.type for event in events]
    assert kinds.index("tools.offered") < kinds.index("model.requested")
    (offered,) = of(events, ToolsOffered)  # the second run was offered the same
    assert [tool.name for tool in offered.tools][:2] == ["demo_echo", "demo_sum"]
    outputs = {done.call_id: done for done in of(events, ToolCompleted)}
    called = {r.call.name: outputs[r.call.call_id].output for r in of(events, ToolRequested)}
    assert (called["demo_echo"], called["demo_note"]) == ("hi", "notes: 1")
    assert not of(events, WorkspaceSnapshotted)  # `demo_note` changes things, but no file
    assert forked is not None

    report = await replay(events)

    assert report.identical, report.describe()


async def test_a_session_that_asks_for_no_server_is_shown_none(tmp_path: Path) -> None:
    async with session(tmp_path, stdio(), config=SessionConfig()) as plain:
        events = await plain.run("!say done")

    assert not of(events, ToolsOffered)
    assert fold(events).offered is None


async def test_a_run_goes_on_without_a_server_that_is_away_and_the_log_says_so(
    tmp_path: Path,
) -> None:
    ready = tmp_path / "ready"
    async with session(tmp_path, stdio("demo", "--require", str(ready))) as demo:
        first = await demo.run(ECHO)
        ready.touch()

        async def back() -> bool:
            return bool(demo.runtime.mcp.offered("demo"))

        await eventually(back)
        second = await demo.run(ECHO)

    assert of(first, ToolsOffered)[0].unavailable == {"demo": "unreachable"}
    assert of(first, ToolCompleted)[-1].error is not None  # there is no such tool yet
    assert of(first, RunCompleted)[0].status == "completed"
    assert [len(offered.tools) for offered in of(second, ToolsOffered)] == [0, 8]
    assert of(second, ToolCompleted)[-1].output == "hi"
    assert of(second, ModelRequested)[0].tools_digest != of(second, ModelRequested)[-1].tools_digest
    report = await replay(second)
    assert report.identical, report.describe()


async def test_a_readonly_session_may_use_the_tools_that_only_read(tmp_path: Path) -> None:
    config = using("demo").model_copy(update={"permission_mode": "readonly"})
    async with session(tmp_path, stdio(), config=config) as demo:
        await demo.run(ECHO)
        events = await demo.run(NOTE)

    decisions = {r.call.name: r.decision for r in of(events, ToolRequested) if r.origin == "model"}
    assert decisions == {"demo_echo": "allow", "demo_note": "deny"}


async def test_the_keys_of_a_recorded_schema_may_come_back_in_any_order(tmp_path: Path) -> None:
    """PostgreSQL hands JSON objects back in an order of its own."""
    async with session(tmp_path, stdio()) as demo:
        events = await demo.run("!say done")
    (offered,) = of(events, ToolsOffered)
    turned = offered.model_copy(
        update={
            "tools": tuple(
                spec.model_copy(
                    update={"parameters": dict(reversed(list(spec.parameters.items())))}
                )
                for spec in offered.tools
            )
        }
    )

    def shown(record: ToolsOffered) -> list[str]:
        return [spec.model_dump_json() for spec in offered_specs(record)]

    assert shown(turned) == shown(offered)
