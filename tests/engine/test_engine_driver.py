"""The driver end to end: a scripted model, fake tools and a fake sandbox on the real MemoryStore
and MemoryBus."""

from __future__ import annotations

import asyncio
import contextlib
import threading
from collections.abc import AsyncIterator, Callable, Mapping, Sequence

import pytest
from engine_kit import (
    PASS,
    FakeSandbox,
    FakeTool,
    FakeTools,
    Kit,
    ScriptedStep,
    bad_call,
    call,
    models,
    quiet,
    standard_tools,
    step,
)
from pydantic import JsonValue

from singletree.bus.memory import MemoryBus
from singletree.config import EndpointConfig
from singletree.events import (
    Appended,
    ApprovalRequested,
    ApprovalResolved,
    Budgets,
    BusItem,
    CancelRequested,
    Check,
    CheckCompleted,
    Delta,
    ErrorInfo,
    EventData,
    Features,
    FilesProbed,
    GuardIntervened,
    MessageDelivered,
    ModelCompleted,
    ModelFailed,
    ModelRequested,
    Ref,
    RunCompleted,
    RunStarted,
    SessionConfig,
    Timing,
    ToolCompleted,
    ToolRequested,
    ToolStarted,
    Usage,
    UserMessage,
    WorkspaceSnapshotted,
)
from singletree.protocols import (
    AssistantStep,
    Capabilities,
    DeltaSink,
    DirEntry,
    DriveResult,
    ExecResult,
    ExistenceCheck,
    FileChange,
    HarnessNote,
    ModelClient,
    ModelError,
    NotFound,
    PreparedStep,
    QueueFull,
    QueueNotice,
    RefTable,
    SandboxError,
    SandboxUnavailable,
    SlotLease,
    Step,
    ToolContext,
    ToolOutcome,
    ToolOutput,
    ToolSpec,
    TranscriptItem,
    UserTurn,
)
from singletree.scheduler import SlotScheduler
from singletree.testing import (
    ImmediateScheduler,
    NullModelClient,
    ScriptedStepRunner,
    StaticModels,
)

OPENING = ["session.created", "user.message", "run.started", "message.delivered"]
MODEL_STEP = ["model.requested", "model.completed"]


class GatedSteps(ScriptedStepRunner):
    """Holds every model call from the `first_held`-th on until the test opens the gate, so
    input can arrive mid-call."""

    def __init__(self, steps: Sequence[ScriptedStep], *, first_held: int = 1) -> None:
        super().__init__(steps)
        self._passing = first_held - 1  # calls still to let through without waiting
        self.entered = asyncio.Event()
        self.gate = asyncio.Event()
        self.stopped = asyncio.Event()
        self.cancelled = 0

    async def execute(
        self,
        prepared: PreparedStep,
        client: ModelClient,
        *,
        config: SessionConfig,
        tools: Sequence[ToolSpec],
        refs: RefTable,
        slot_id: int | None,
        new_call_id: Callable[[], str],
        on_delta: DeltaSink | None = None,
        exists: ExistenceCheck | None = None,
        final_only: bool = False,
    ) -> Step:
        if self._passing > 0:
            self._passing -= 1
        else:
            self.entered.set()
            try:
                await self.gate.wait()
            except asyncio.CancelledError:
                self.cancelled += 1
                self.stopped.set()
                raise
        return await super().execute(
            prepared,
            client,
            config=config,
            tools=tools,
            refs=refs,
            slot_id=slot_id,
            new_call_id=new_call_id,
            on_delta=on_delta,
            exists=exists,
            final_only=final_only,
        )


class FakeScheduler(ImmediateScheduler):
    """Grants a fixed slot, after refusing the first `queue_full` leases."""

    def __init__(
        self, *, queue_full: int = 0, slot_id: int | None = 0, queue_ms: float = 0
    ) -> None:
        self._queue_full = queue_full
        self._slot_id = slot_id
        self._queue_ms = queue_ms
        self.leases: list[tuple[str, str, str]] = []

    @contextlib.asynccontextmanager
    async def lease(
        self,
        *,
        endpoint: str,
        session_id: str,
        tenant_id: str,
        on_queued: QueueNotice | None = None,
    ) -> AsyncIterator[SlotLease]:
        self.leases.append((endpoint, session_id, tenant_id))
        if self._queue_full > 0:
            self._queue_full -= 1
            raise QueueFull(retry_after_s=2)
        yield SlotLease(slot_id=self._slot_id, queue_ms=self._queue_ms)


def overloaded(transcript: Sequence[TranscriptItem]) -> Step:
    raise ModelError("http_503", "the model server is loading", retryable=True)


def kinds(transcript: Sequence[TranscriptItem]) -> list[str]:
    return [item.kind for item in transcript]


CHANGED = (Ref(kind="file", value="changed.txt"),)  # what the kit's sandbox reports as changed


async def driven(steps: Sequence[ScriptedStep], config: SessionConfig | None = None) -> Kit:
    """A session that was sent one message and driven until the engine stopped."""
    kit = await Kit(steps).open(config)
    await kit.say("go")
    await kit.drive()
    return kit


async def finished(kit: Kit) -> RunCompleted:
    return (await kit.of(RunCompleted))[-1]


# ---- runs


async def test_a_session_with_no_input_is_idle_and_nothing_is_appended() -> None:
    kit = await Kit().open()
    assert await kit.drive() == DriveResult(outcome="idle", seen_seq=1)
    assert await kit.types() == ["session.created"]


async def test_a_message_starts_a_run_and_a_plain_answer_completes_it() -> None:
    kit = await Kit([step(text="Hello.")]).open()
    await kit.say("hi")

    assert await kit.drive() == DriveResult(outcome="idle", seen_seq=7)

    assert await kit.types() == [*OPENING, *MODEL_STEP, "run.completed"]
    done = await finished(kit)
    assert (done.run_id, done.status, done.final_text) == ("run_1", "completed", "Hello.")
    assert (done.verified, done.steps) == (None, 1)
    assert kit.steps.transcripts == [(UserTurn(message_id="m1", text="hi"),)]
    session = await kit.store.get_session(kit.session_id)
    assert session is not None
    assert session.status == "idle"


async def test_an_unknown_session_is_an_error() -> None:
    kit = await Kit().open()
    with pytest.raises(NotFound):
        await kit.engine.drive("ses_missing", worker_id="w1")


# ---- tools


async def test_tool_calls_are_recorded_before_they_run_in_order_and_shown_to_the_model() -> None:
    log_when_run: list[str] = []

    async def read(args: Mapping[str, JsonValue], ctx: ToolContext) -> ToolOutput:
        log_when_run.append((await kit.types())[-1])
        return ToolOutput(ok=True, output=f"contents of {args['path']}")

    script = [
        step(call("c1", "read_file", path="a.py"), call("c2", "read_file", path="b.py")),
        step(text="Read both."),
    ]
    kit = await Kit(script, tools=standard_tools(read_file=read)).open()
    await kit.say("read them")
    await kit.drive()

    assert await kit.types() == [
        *OPENING,
        *MODEL_STEP,
        "tool.requested",
        "tool.requested",
        "tool.started",
        "tool.completed",
        "tool.started",
        "tool.completed",
        *MODEL_STEP,
        "run.completed",
    ]
    assert log_when_run == ["tool.started", "tool.started"]
    assert kit.tools.ran == ["c1", "c2"]
    first, second = await kit.of(ModelRequested)
    assert (first.step, second.step) == (1, 2)
    assert (first.run_id, first.endpoint, first.model, first.protocol) == (
        "run_1",
        "default",
        "test",
        "native",
    )
    assert first.messages_digest != second.messages_digest
    assert kit.steps.transcripts[1][2:] == (
        ToolOutcome(call_id="c1", name="read_file", ok=True, output="contents of a.py"),
        ToolOutcome(call_id="c2", name="read_file", ok=True, output="contents of b.py"),
    )
    assert (await finished(kit)).steps == 2


async def test_what_a_tool_returns_is_recorded_and_its_refs_reach_the_reference_table() -> None:
    async def read(args: Mapping[str, JsonValue], ctx: ToolContext) -> ToolOutput:
        kit.clock.elapsed += 0.25
        return ToolOutput(
            ok=True,
            output="head ... tail",
            refs=(Ref(kind="file", value="a.py"),),
            truncated=True,
            full_output_path=f".singletree/outputs/{ctx.call_id}.txt",
        )

    script = [step(call("c1", "read_file", path="a.py")), step(text="Done.")]
    kit = await Kit(script, tools=standard_tools(read_file=read)).open()
    await kit.say("go")
    await kit.drive()

    assert await kit.of(ToolCompleted) == [
        ToolCompleted(
            call_id="c1",
            ok=True,
            output="head ... tail",
            refs=(Ref(kind="file", value="a.py"),),
            duration_ms=250,
            truncated=True,
            full_output_path=".singletree/outputs/c1.txt",
        )
    ]
    assert (await kit.state()).refs == {"file": ("a.py",)}


class ListedSandbox(FakeSandbox):
    """Holds a file and a directory, and refuses to look at `locked`."""

    async def stat(self, path: str) -> DirEntry | None:
        if path == "locked":
            raise SandboxError("locked cannot be inspected")
        entries = {
            "made.txt": DirEntry(path="made.txt", is_dir=False, size=3),
            "src": DirEntry(path="src", is_dir=True),
        }
        return entries.get(path)


async def test_the_step_runner_can_ask_whether_a_file_or_directory_exists() -> None:
    kit = await Kit([step(text="Done.")], sandbox=ListedSandbox()).open()
    await kit.say("go")
    await kit.drive()

    exists = kit.steps.exists
    assert exists is not None
    assert await exists("file", "made.txt")
    assert await exists("dir", "src")
    assert not await exists("file", "src")
    assert not await exists("dir", "made.txt")
    assert not await exists("file", "missing.txt")
    assert not await exists("file", "locked")
    assert not await exists("ticket", "made.txt")


async def test_a_mutating_tool_is_followed_by_a_snapshot() -> None:
    kit = await driven(
        [step(call("c1", "write_file", path="a.py", content="x")), step(text="Done.")]
    )
    assert (await kit.types())[6:10] == [
        "tool.requested",
        "tool.started",
        "tool.completed",
        "workspace.snapshotted",
    ]
    assert await kit.of(WorkspaceSnapshotted) == [
        WorkspaceSnapshotted(snapshot_id="snap_1", call_id="c1", files_changed=1, refs=CHANGED)
    ]
    assert (await kit.state()).last_snapshot_id == "snap_1"


async def test_files_a_call_left_behind_join_the_references(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A shell command's output file is named by no tool result. Without this the model could
    not name it where reference arguments are limited to the known files."""
    kit = await Kit(
        [
            step(call("c0", "list_files")),
            step(call("c1", "run", command="sha256sum a.py > out/SUMS")),
            step(text="Done."),
        ]
    ).open()

    async def diff(session_id: str, older: str | None, newer: str) -> list[FileChange]:
        return [
            FileChange(path=".singletree/outputs/c1.txt", change="added"),
            FileChange(path="a.py", change="modified"),
            FileChange(path="gone.txt", change="deleted"),
            FileChange(path="out/SUMS", change="added"),
        ]

    monkeypatch.setattr(kit.sandboxes, "diff", diff)
    await kit.say("go")
    await kit.drive()

    made = (Ref(kind="file", value="out/SUMS"),)
    assert await kit.of(WorkspaceSnapshotted) == [
        WorkspaceSnapshotted(snapshot_id="snap_1", call_id="c1", files_changed=4, refs=made)
    ]
    assert (await kit.state()).refs["file"] == ("a.py", "b.py", "out/SUMS")


async def test_the_files_one_call_adds_to_the_references_are_bounded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    kit = await Kit([step(call("c1", "run", command="tar xf all.tar")), step(text="Done.")]).open()

    async def diff(session_id: str, older: str | None, newer: str) -> list[FileChange]:
        return [FileChange(path=f"unpacked/{number:03}", change="added") for number in range(80)]

    monkeypatch.setattr(kit.sandboxes, "diff", diff)
    await kit.say("go")
    await kit.drive()

    (snapshot,) = await kit.of(WorkspaceSnapshotted)
    assert snapshot.files_changed == 80
    assert [ref.value for ref in snapshot.refs] == [f"unpacked/{number:03}" for number in range(50)]


async def test_no_snapshot_for_reading_tools_or_when_snapshots_are_off() -> None:
    script = [
        step(call("c1", "read_file", path="a.py"), call("c2", "write_file", path="a.py")),
        step(text="Done."),
    ]
    kit = await driven(script)
    assert [snapshot.call_id for snapshot in await kit.of(WorkspaceSnapshotted)] == ["c2"]
    kit = await driven(script, quiet(Features(env_brief=False, snapshots=False)))
    assert await kit.of(WorkspaceSnapshotted) == []


@pytest.mark.parametrize(
    ("outcome", "reason"),
    [
        (None, "too_large"),
        (SandboxError("the disk is full"), "failed"),
        (SandboxUnavailable("the Docker daemon is not running"), "failed"),
    ],
    ids=["too_large", "failed", "unavailable"],
)
async def test_a_snapshot_that_could_not_be_taken_is_recorded_as_missing(
    monkeypatch: pytest.MonkeyPatch, outcome: Exception | None, reason: str
) -> None:
    script = [
        step(call("c1", "write_file", path="a.py", content="x")),
        step(call("c2", "write_file", path="a.py", content="y")),
        step(text="Done."),
    ]
    kit = await Kit(script).open()
    take = kit.sandboxes.snapshot

    async def only_the_first(session_id: str) -> str | None:
        if not kit.sandboxes.snapshots:
            return await take(session_id)
        if outcome is not None:
            raise outcome
        return None

    monkeypatch.setattr(kit.sandboxes, "snapshot", only_the_first)
    await kit.say("go")
    await kit.drive()

    assert await kit.of(WorkspaceSnapshotted) == [
        WorkspaceSnapshotted(snapshot_id="snap_1", call_id="c1", files_changed=1, refs=CHANGED),
        WorkspaceSnapshotted(snapshot_id=None, call_id="c2", reason=reason),
    ]
    assert (await kit.state()).last_snapshot_id == "snap_1"
    assert (await finished(kit)).status == "completed"


async def test_a_snapshot_is_recorded_when_the_log_names_one_the_sandbox_never_took(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An imported log carries the snapshot ids of the workspace it was exported from. They
    must not cost the session its own snapshots, nor end the drive."""
    kit = await Kit(
        [step(call("c1", "write_file", path="a.py", content="x")), step(text="Done.")]
    ).open()
    await kit.send(WorkspaceSnapshotted(snapshot_id="0" * 32))
    compared: list[str | None] = []

    async def diff(session_id: str, older: str | None, newer: str) -> list[FileChange]:
        compared.append(older)
        if older is not None and older not in kit.sandboxes.snapshots:
            raise NotFound(f"snapshot {older}")
        return [FileChange(path="a.py", change="added")]

    monkeypatch.setattr(kit.sandboxes, "diff", diff)
    await kit.say("go")
    await kit.drive()

    assert (await kit.of(WorkspaceSnapshotted))[-1] == WorkspaceSnapshotted(
        snapshot_id="snap_1",
        call_id="c1",
        files_changed=1,
        refs=(Ref(kind="file", value="a.py"),),
    )
    assert compared == ["0" * 32, None]
    assert (await finished(kit)).status == "completed"


async def test_a_tool_that_raises_is_a_failed_call_and_the_run_goes_on() -> None:
    async def broken(args: Mapping[str, JsonValue], ctx: ToolContext) -> ToolOutput:
        raise ValueError("disk on fire")

    script = [step(call("c1", "read_file", path="a.py")), step(text="It failed.")]
    kit = await Kit(script, tools=standard_tools(read_file=broken)).open()
    await kit.say("go")
    await kit.drive()

    (closed,) = await kit.of(ToolCompleted)
    assert closed.error == ErrorInfo(
        kind="tool_crashed", message="read_file crashed: ValueError: disk on fire"
    )
    assert not closed.ok
    assert kit.steps.transcripts[1][-1] == ToolOutcome(
        call_id="c1", name="read_file", ok=False, output=closed.error.message
    )
    assert (await finished(kit)).status == "completed"


async def test_a_tool_that_hangs_is_stopped_at_its_timeout() -> None:
    async def hang(args: Mapping[str, JsonValue], ctx: ToolContext) -> ToolOutput:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    tools = FakeTools(FakeTool("read_file", hang))
    script = [step(call("c1", "read_file", path="a.py")), step(text="It hung.")]
    kit = await Kit(script, tools=tools).open(quiet(budgets=Budgets(tool_timeout_s=0.01)))
    await kit.say("go")
    await kit.drive()

    (closed,) = await kit.of(ToolCompleted)
    assert closed.error == ErrorInfo(
        kind="timeout", message="read_file did not finish within 0.01 s."
    )
    assert (await finished(kit)).status == "completed"


# ---- permissions


async def test_auto_mode_runs_every_call_without_asking() -> None:
    kit = await driven([step(call("c1", "run", command="make")), step(text="Built.")])
    (requested,) = await kit.of(ToolRequested)
    assert (requested.decision, requested.rule, requested.model_call_id) == (
        "allow",
        "auto",
        (await kit.of(ModelRequested))[0].call_id,
    )
    assert kit.tools.ran == ["c1"]


async def test_readonly_mode_denies_mutating_tools_and_tells_the_model() -> None:
    script = [
        step(call("c1", "write_file", path="a.py"), call("c2", "read_file", path="a.py")),
        step(text="I cannot write."),
    ]
    kit = await driven(script, quiet(permission_mode="readonly"))

    assert [r.decision for r in await kit.of(ToolRequested)] == ["deny", "allow"]
    assert kit.tools.ran == ["c2"]
    denied = (await kit.of(ToolCompleted))[0]
    assert denied == ToolCompleted(
        call_id="c1",
        ok=False,
        error=ErrorInfo(
            kind="denied", message="This session is read-only, so write_file is not allowed."
        ),
    )
    assert (await finished(kit)).status == "completed"


async def test_writes_under_the_harness_directory_are_denied_even_in_auto_mode() -> None:
    script = [
        step(call("c1", "write_file", path=".singletree/outputs/c0.txt", content="x")),
        step(text="Refused."),
    ]
    kit = await driven(script)
    (requested,) = await kit.of(ToolRequested)
    assert (requested.decision, requested.rule) == ("deny", "harness_dir")
    assert kit.tools.ran == []


async def test_ask_mode_waits_for_approval_and_approval_once_covers_one_call() -> None:
    script = [
        step(call("c1", "write_file", path="a.py"), call("c2", "read_file", path="a.py")),
        step(call("c3", "write_file", path="b.py")),
    ]
    kit = await Kit(script).open(quiet(permission_mode="ask"))
    await kit.say("write two files")

    waiting = await kit.drive()

    assert waiting.outcome == "waiting"
    assert await kit.of(ApprovalRequested) == [
        ApprovalRequested(call_id="c1", summary='write_file({"path":"a.py"})')
    ]
    assert kit.tools.ran == []
    session = await kit.store.get_session(kit.session_id)
    assert session is not None
    assert session.status == "waiting"

    await kit.send(ApprovalResolved(call_id="c1", decision="allow"))
    again = await kit.drive()

    assert kit.tools.ran == ["c1", "c2"]
    assert again.outcome == "waiting"
    assert [request.call_id for request in await kit.of(ApprovalRequested)] == ["c1", "c3"]


async def test_approval_for_the_session_covers_later_calls_of_that_tool() -> None:
    script = [
        step(call("c1", "write_file", path="a.py")),
        step(call("c2", "write_file", path="b.py"), call("c3", "run", command="make")),
    ]
    kit = await Kit(script).open(quiet(permission_mode="ask"))
    await kit.say("write two files")
    await kit.drive()
    await kit.send(ApprovalResolved(call_id="c1", decision="allow", scope="session"))

    result = await kit.drive()

    decisions = {r.call.call_id: (r.decision, r.rule) for r in await kit.of(ToolRequested)}
    assert decisions == {
        "c1": ("ask", "ask"),
        "c2": ("allow", "session_grant"),
        "c3": ("ask", "ask"),
    }
    assert kit.tools.ran == ["c1", "c2"]
    assert result.outcome == "waiting"
    assert (await kit.of(ApprovalRequested))[-1].call_id == "c3"


async def test_a_call_the_user_denies_does_not_run_and_the_model_is_told() -> None:
    script = [step(call("c1", "run", command="rm -rf build")), step(text="Left it alone.")]
    kit = await Kit(script).open(quiet(permission_mode="ask"))
    await kit.say("clean up")
    await kit.drive()
    await kit.send(ApprovalResolved(call_id="c1", decision="deny", note="keep the build"))

    result = await kit.drive()

    assert kit.tools.ran == []
    assert kit.steps.transcripts[1][-1] == ToolOutcome(
        call_id="c1",
        name="run",
        ok=False,
        output="The user did not allow this call. They said: keep the build",
    )
    assert result.outcome == "idle"
    assert (await finished(kit)).status == "completed"


# ---- delivery modes


async def test_an_after_turn_message_waits_for_the_run_to_end_and_starts_the_next() -> None:
    async def read(args: Mapping[str, JsonValue], ctx: ToolContext) -> ToolOutput:
        await kit.say("and then this")
        return ToolOutput(ok=True, output="contents")

    script = [step(call("c1", "read_file", path="a.py")), step(text="First."), step(text="Second.")]
    kit = await Kit(script, tools=standard_tools(read_file=read)).open()
    await kit.say("do this")
    await kit.drive()

    assert await kit.types() == [
        *OPENING,
        *MODEL_STEP,
        "tool.requested",
        "tool.started",
        "user.message",
        "tool.completed",
        *MODEL_STEP,
        "run.completed",
        "run.started",
        "message.delivered",
        *MODEL_STEP,
        "run.completed",
    ]
    assert kinds(kit.steps.transcripts[1]) == ["user", "assistant", "tool"]
    assert kit.steps.transcripts[2][-2:] == (
        AssistantStep(call_id=(await kit.of(ModelCompleted))[1].call_id, text="First."),
        UserTurn(message_id="m2", text="and then this"),
    )
    assert [done.final_text for done in await kit.of(RunCompleted)] == ["First.", "Second."]


async def test_a_next_step_message_is_delivered_before_the_next_model_call() -> None:
    async def read(args: Mapping[str, JsonValue], ctx: ToolContext) -> ToolOutput:
        await kit.say("use tabs", delivery="next_step")
        return ToolOutput(ok=True, output="contents")

    script = [step(call("c1", "read_file", path="a.py")), step(text="With tabs.")]
    kit = await Kit(script, tools=standard_tools(read_file=read)).open()
    await kit.say("format it")
    await kit.drive()

    assert (await kit.types())[9:] == [
        "tool.completed",
        "message.delivered",
        *MODEL_STEP,
        "run.completed",
    ]
    assert kit.steps.transcripts[1][-1] == UserTurn(message_id="m2", text="use tabs")
    assert len(await kit.of(RunCompleted)) == 1


async def test_an_interrupt_cancels_the_model_call_and_is_delivered_before_the_next() -> None:
    steps = GatedSteps([step(text="Doing the new thing.")])
    kit = await Kit(steps).open()
    await kit.say("do the old thing")
    driving = asyncio.create_task(kit.drive())
    await steps.entered.wait()

    await kit.say("stop, do the new thing", delivery="interrupt")
    await asyncio.wait_for(steps.stopped.wait(), 1)
    steps.gate.set()
    await asyncio.wait_for(driving, 1)

    assert (await kit.types())[4:] == [
        "model.requested",
        "user.message",
        "model.failed",
        "message.delivered",
        *MODEL_STEP,
        "run.completed",
    ]
    (stopped,) = await kit.of(ModelFailed)
    assert stopped.error.kind == "interrupted"
    assert kit.sleeps == []  # not a model fault: no backoff, no retry counted
    assert [item.text for item in steps.transcripts[0] if isinstance(item, UserTurn)] == [
        "do the old thing",
        "stop, do the new thing",
    ]


# ---- cancel


async def test_cancel_during_a_model_call_cancels_the_call_and_ends_the_run() -> None:
    steps = GatedSteps([step(text="never said")])
    kit = await Kit(steps).open()
    await kit.say("go")
    driving = asyncio.create_task(kit.drive())
    await steps.entered.wait()

    await kit.send(CancelRequested())
    result = await asyncio.wait_for(driving, 1)

    assert steps.cancelled == 1
    assert (await kit.types())[4:] == [
        "model.requested",
        "cancel.requested",
        "model.failed",
        "run.completed",
    ]
    assert (await kit.of(ModelFailed))[0].error.kind == "cancelled"
    assert (await finished(kit)).status == "cancelled"
    assert result == DriveResult(outcome="idle", seen_seq=8)


async def test_cancel_during_a_tool_stops_the_tool_and_ends_the_run() -> None:
    entered = asyncio.Event()
    stopped: list[str] = []

    async def hang(args: Mapping[str, JsonValue], ctx: ToolContext) -> ToolOutput:
        entered.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            stopped.append(ctx.call_id)
            raise
        raise AssertionError("unreachable")

    script = [step(call("c1", "run", command="sleep 600"), call("c2", "read_file", path="a.py"))]
    kit = await Kit(script, tools=standard_tools(run=hang)).open()
    await kit.say("go")
    driving = asyncio.create_task(kit.drive())
    await entered.wait()

    await kit.send(CancelRequested())
    await asyncio.wait_for(driving, 1)

    assert stopped == ["c1"]
    assert (await kit.types())[8:] == [
        "tool.started",
        "cancel.requested",
        "tool.completed",
        "tool.completed",
        "run.completed",
    ]
    closed = await kit.of(ToolCompleted)
    assert [(c.call_id, c.ok, c.error and c.error.kind) for c in closed] == [
        ("c1", False, "cancelled"),
        ("c2", False, "cancelled"),
    ]
    assert kit.tools.ran == ["c1"]
    assert (await finished(kit)).status == "cancelled"


async def test_a_cancel_that_arrives_when_no_run_is_open_stops_nothing() -> None:
    kit = await Kit([step(text="Hello.")]).open()
    await kit.say("go")
    await kit.send(CancelRequested())
    await kit.drive()
    assert [done.status for done in await kit.of(RunCompleted)] == ["completed"]


async def test_a_cancel_the_bus_never_announced_still_stops_the_model_call() -> None:
    steps = GatedSteps([step(text="never said")])
    kit = await Kit(steps, poll_s=0.01).open()
    await kit.say("go")
    driving = asyncio.create_task(kit.drive())
    await steps.entered.wait()

    await kit.send(CancelRequested(), announce=False)
    await asyncio.wait_for(driving, 1)

    assert steps.cancelled == 1
    assert (await finished(kit)).status == "cancelled"


class DeafBus(MemoryBus):
    """Every subscription ends at once, as when the bus drops a reader that fell behind."""

    @contextlib.asynccontextmanager
    async def subscribe(self, session_id: str) -> AsyncIterator[AsyncIterator[BusItem]]:
        async def ended() -> AsyncIterator[BusItem]:
            return
            yield

        yield ended()


async def test_a_drive_whose_subscription_ended_says_so_and_follows_the_log(
    caplog: pytest.LogCaptureFixture,
) -> None:
    steps = GatedSteps([step(text="never said")])
    kit = await Kit(steps, bus=DeafBus(), poll_s=0.01).open()
    await kit.say("go")
    driving = asyncio.create_task(kit.drive())
    await steps.entered.wait()

    await kit.send(CancelRequested())
    await asyncio.wait_for(driving, 1)

    assert (await finished(kit)).status == "cancelled"
    warnings = [r for r in caplog.records if "bus subscription ended" in r.getMessage()]
    assert len(warnings) == 1


# ---- budgets


async def test_the_step_budget_ends_the_run_before_the_pending_call_runs() -> None:
    kit = await driven(
        [step(call("c1", "read_file", path="a.py"))], quiet(budgets=Budgets(max_steps=1))
    )
    done = await finished(kit)
    assert done.error is not None
    assert (done.status, done.error.kind, done.steps) == ("budget_exhausted", "max_steps", 1)
    assert kit.tools.ran == []
    assert (await kit.types())[-2:] == ["tool.completed", "run.completed"]


async def test_the_token_budget_counts_prompt_and_completion_tokens_over_the_run() -> None:
    usage = Usage(prompt_tokens=30, completion_tokens=10)
    script = [
        step(call("c1", "read_file", path="a.py"), usage=usage),
        step(call("c2", "read_file", path="b.py"), usage=usage),
        step(text="never said"),
    ]
    kit = await driven(script, quiet(budgets=Budgets(max_tokens=80)))
    done = await finished(kit)
    assert done.error is not None
    assert (done.status, done.error.kind) == ("budget_exhausted", "max_tokens")
    assert done.usage == Usage(prompt_tokens=60, completion_tokens=20)
    assert kit.tools.ran == ["c1"]


async def test_the_time_budget_ends_a_run_that_has_gone_on_too_long() -> None:
    async def slow(args: Mapping[str, JsonValue], ctx: ToolContext) -> ToolOutput:
        # A worker heartbeats while a tool runs; without that the lease would run out here.
        assert await kit.store.heartbeat(kit.session_id, "w1", lease_s=3600)
        kit.clock.elapsed += 61
        return ToolOutput(ok=True, output="at last")

    script = [step(call("c1", "read_file", path="a.py")), step(text="never said")]
    kit = await Kit(script, tools=standard_tools(read_file=slow)).open(
        quiet(budgets=Budgets(max_seconds=60))
    )
    await kit.say("go")
    await kit.drive()

    done = await finished(kit)
    assert done.error is not None
    assert (done.status, done.error.kind) == ("budget_exhausted", "max_seconds")
    assert done.duration_ms == 61_000
    assert len(kit.steps.transcripts) == 1


# ---- guards


async def test_a_stalled_model_is_told_and_can_recover() -> None:
    same = [step(call(f"c{n}", "read_file", path="a.py")) for n in range(1, 4)]
    kit = await driven([*same, step(text="I will stop repeating myself.")])

    (note,) = await kit.of(GuardIntervened)
    assert note.kind == "stall"
    assert kit.steps.transcripts[3][-1] == HarnessNote(text=note.note)
    assert (await finished(kit)).status == "completed"


def rereads(count: int) -> list[ScriptedStep]:
    """Steps that read the same file with the same result: every third one is a stall."""
    return [step(call(f"c{n}", "read_file", path="a.py")) for n in range(1, count + 1)]


ALL_TOOLS = ("list_files", "read_file", "write_file", "run")


async def test_a_second_stall_takes_the_tools_away_and_the_answer_completes_the_run() -> None:
    kit = await driven([*rereads(6), step(text="I read a.py. Nothing else is done.")])

    first, second = await kit.of(GuardIntervened)
    assert (first.kind, first.detail) == ("stall", {"trigger": 1})
    assert (second.kind, second.detail) == ("stall", {"trigger": 2, "final_only": True})
    assert kit.steps.offered == [ALL_TOOLS] * 6 + [()]
    assert kit.steps.transcripts[6][-1] == HarnessNote(text=second.note)
    requests = await kit.of(ModelRequested)
    assert len({request.tools_digest for request in requests[:6]}) == 1
    assert requests[6].tools_digest != requests[5].tools_digest
    done = await finished(kit)
    assert (done.status, done.final_text, done.steps) == (
        "completed",
        "I read a.py. Nothing else is done.",
        7,
    )


@pytest.mark.parametrize(
    "reply", [step(text=""), step(call("c7", "read_file", path="a.py"), text="Once more.")]
)
async def test_no_usable_answer_to_the_step_without_tools_ends_the_run_as_stalled(
    reply: Step,
) -> None:
    kit = await driven([*rereads(6), reply])

    assert kit.steps.offered[6] == ()
    assert kit.tools.ran == [f"c{n}" for n in range(1, 7)]
    assert [note.kind for note in await kit.of(GuardIntervened)] == ["stall", "stall"]
    done = await finished(kit)
    assert done.error is not None
    assert (done.status, done.error.kind, done.final_text, done.steps) == (
        "stalled",
        "stalled",
        "",
        7,
    )
    assert "did not give one" in done.error.message


async def test_an_answer_cut_by_the_output_limit_completes_the_run_and_stays_marked_as_cut() -> (
    None
):
    cut = Step(text="I read a.py. The rest of the wo", finish_reason="length")
    kit = await driven([*rereads(6), cut])

    answered = (await kit.of(ModelCompleted))[-1]
    assert (answered.text, answered.finish_reason, answered.parse_error) == (
        cut.text,
        "length",
        None,
    )
    done = await finished(kit)
    assert (done.status, done.final_text, done.error) == ("completed", cut.text, None)


async def test_a_fault_in_the_step_without_tools_is_retried_without_tools() -> None:
    kit = await driven([*rereads(6), overloaded, step(text="I read a.py.")])

    assert kit.steps.offered[6:] == [(), ()]
    assert (await kit.types())[-5:] == [
        "model.requested",
        "model.failed",
        *MODEL_STEP,
        "run.completed",
    ]
    assert (await finished(kit)).status == "completed"


async def test_a_message_from_the_user_while_the_answer_is_due_gives_the_tools_back() -> None:
    script = [
        *rereads(6),
        step(call("c7", "read_file", path="b.py")),
        step(text="b.py is read as well."),
    ]
    steps = GatedSteps(script, first_held=7)
    kit = await Kit(steps).open()
    await kit.say("go")
    driving = asyncio.create_task(kit.drive())
    await steps.entered.wait()  # the step that may only answer is under way

    await kit.say("Stop. Read b.py instead.", delivery="interrupt")
    await steps.stopped.wait()
    steps.gate.set()
    await asyncio.wait_for(driving, 1)

    assert steps.offered == [ALL_TOOLS] * 8  # the call without tools never got an answer
    requests = await kit.of(ModelRequested)
    with_all_tools = [request.tools_digest == requests[0].tools_digest for request in requests]
    assert with_all_tools == [True] * 6 + [False] + [True] * 2
    assert kit.tools.ran == [f"c{n}" for n in range(1, 8)]
    assert [note.detail for note in await kit.of(GuardIntervened)] == [
        {"trigger": 1},
        {"trigger": 2, "final_only": True},
    ]
    done = await finished(kit)
    assert (done.status, done.final_text) == ("completed", "b.py is read as well.")


async def test_with_final_on_stall_off_three_stalls_end_the_run_as_before() -> None:
    config = quiet(Features(env_brief=False, final_on_stall=False))
    kit = await driven(rereads(9), config)

    tool_step = [*MODEL_STEP, "tool.requested", "tool.started", "tool.completed"]
    assert (await kit.types())[4:] == [
        *tool_step * 3,
        "guard.intervened",
        *tool_step * 3,
        "guard.intervened",
        *tool_step * 3,
        "run.completed",
    ]
    notes = await kit.of(GuardIntervened)
    assert [(note.kind, note.detail) for note in notes] == [
        ("stall", {"trigger": 1}),
        ("stall", {"trigger": 2}),
    ]
    assert notes[0].note == notes[1].note
    assert kit.steps.offered == [ALL_TOOLS] * 9
    done = await finished(kit)
    assert (done.status, done.steps) == ("stalled", 9)


async def test_a_model_that_keeps_calling_tools_wrongly_is_told_then_stopped() -> None:
    kit = await driven([step(bad_call(f"c{n}")) for n in range(1, 7)])

    (note,) = await kit.of(GuardIntervened)
    assert note.kind == "repair_limit"
    assert kinds(kit.steps.transcripts[3])[-1] == "note"
    assert kit.tools.ran == []
    closed = await kit.of(ToolCompleted)
    assert len(closed) == 6
    assert closed[0].error == bad_call("c1").invalid
    done = await finished(kit)
    assert done.error is not None
    assert (done.status, done.error.kind) == ("failed", "repair_limit")


async def test_an_empty_reply_gets_a_note_and_the_model_is_asked_again() -> None:
    kit = await driven([step(text=""), step(text="Here it is.")])
    assert (await kit.types())[4:] == [
        *MODEL_STEP,
        "guard.intervened",
        *MODEL_STEP,
        "run.completed",
    ]
    assert kinds(kit.steps.transcripts[1]) == ["user", "note"]
    done = await finished(kit)
    assert (done.status, done.final_text) == ("completed", "Here it is.")


async def test_three_empty_replies_in_a_row_fail_the_run() -> None:
    kit = await driven([step(text="")] * 3)
    done = await finished(kit)
    assert done.error is not None
    assert (done.status, done.error.kind, done.final_text) == ("failed", "unusable_output", "")


# ---- completion checks

TESTS = Check(name="tests", command="pytest -q", timeout_s=30)
FAIL = ExecResult(exit_code=1, stdout="FAILED test_add", stderr="1 failed")


async def checked(
    steps: Sequence[ScriptedStep], results: Sequence[ExecResult], **budgets: int
) -> Kit:
    kit = Kit(steps, sandbox=FakeSandbox({TESTS.command: results}))
    await kit.open(quiet(budgets=Budgets(**budgets)))
    await kit.say("make the tests pass", checks=[TESTS])
    await kit.drive()
    return kit


async def test_passing_checks_complete_the_run_as_verified() -> None:
    kit = await checked([step(text="Done.")], [PASS])
    assert (await kit.types())[4:] == [*MODEL_STEP, "check.completed", "run.completed"]
    assert await kit.of(CheckCompleted) == [CheckCompleted(name="tests", ok=True, exit_code=0)]
    assert kit.sandboxes.sandbox.commands == ["pytest -q"]
    done = await finished(kit)
    assert (done.status, done.verified, done.final_text) == ("completed", True, "Done.")


async def test_a_failing_check_sends_the_model_back_until_it_passes() -> None:
    kit = await checked([step(text="Done."), step(text="Fixed.")], [FAIL, PASS])

    assert (await kit.types())[4:] == [
        *MODEL_STEP,
        "check.completed",
        "guard.intervened",
        *MODEL_STEP,
        "check.completed",
        "run.completed",
    ]
    failed = (await kit.of(CheckCompleted))[0]
    assert (failed.ok, failed.exit_code, failed.output) == (False, 1, "FAILED test_add\n1 failed")
    note = kit.steps.transcripts[1][-1]
    assert isinstance(note, HarnessNote)
    assert "FAILED test_add\n1 failed" in note.text
    done = await finished(kit)
    assert (done.status, done.verified, done.final_text) == ("completed", True, "Fixed.")


async def test_checks_run_on_an_answer_given_without_tools_and_a_failure_gives_them_back() -> None:
    fix = step(call("c7", "write_file", path="a.py", content="fixed"))
    kit = await checked([*rereads(6), step(text="Done."), fix, step(text="Fixed.")], [FAIL, PASS])

    assert kit.steps.offered == [ALL_TOOLS] * 6 + [()] + [ALL_TOOLS] * 2
    assert [note.kind for note in await kit.of(GuardIntervened)] == [
        "stall",
        "stall",
        "check_failed",
    ]
    assert [check.ok for check in await kit.of(CheckCompleted)] == [False, True]
    assert kit.tools.ran[-1] == "c7"
    done = await finished(kit)
    assert (done.status, done.verified, done.final_text) == ("completed", True, "Fixed.")


async def test_checks_that_never_pass_end_the_run_unverified_after_the_allowed_rounds() -> None:
    answers = [step(text=f"Attempt {n}.") for n in (1, 2, 3)]
    kit = await checked(answers, [FAIL], max_check_rounds=2)

    assert [note.kind for note in await kit.of(GuardIntervened)] == ["check_failed"] * 2
    assert len(await kit.of(CheckCompleted)) == 3
    done = await finished(kit)
    assert (done.status, done.verified, done.final_text) == ("completed", False, "Attempt 3.")


async def test_a_check_that_times_out_fails() -> None:
    hung = ExecResult(exit_code=None, stdout="collecting", stderr="", timed_out=True)
    kit = await checked([step(text="Done.")], [hung], max_check_rounds=0)
    assert await kit.of(CheckCompleted) == [
        CheckCompleted(name="tests", ok=False, output="collecting\n(timed out after 30 s)")
    ]
    assert (await finished(kit)).verified is False


async def test_a_check_the_sandbox_could_not_run_fails_and_the_outage_is_logged(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def down(session_id: str, tenant_id: str) -> FakeSandbox:
        raise SandboxUnavailable("the Docker daemon is not running")

    kit = await Kit([step(text="Done.")]).open(quiet(budgets=Budgets(max_check_rounds=0)))
    monkeypatch.setattr(kit.sandboxes, "get", down)
    await kit.say("make the tests pass", checks=[TESTS])
    await kit.drive()

    assert await kit.of(CheckCompleted) == [
        CheckCompleted(name="tests", ok=False, output="the Docker daemon is not running")
    ]
    logged = [r for r in caplog.records if "completion check could not run" in r.getMessage()]
    assert [record.levelname for record in logged] == ["ERROR"]
    assert (await finished(kit)).verified is False


# ---- the files the request names

ASKED = "Write the sum to `answer.txt`."


async def named(
    steps: Sequence[ScriptedStep],
    text: str = ASKED,
    *,
    files: Sequence[str] = (),
    config: SessionConfig | None = None,
    checks: Sequence[Check] = (),
) -> Kit:
    kit = Kit(steps, sandbox=FakeSandbox(files=files))
    await kit.open(config)
    await kit.say(text, checks=checks)
    await kit.drive()
    return kit


async def test_an_answer_given_instead_of_the_named_file_is_sent_back_once_to_write_it() -> None:
    write = step(call("c1", "write_file", path="answer.txt", content="8"))
    kit = await named([step(text="8"), write, step(text="Wrote it.")])

    assert (await kit.types())[4:] == [
        *MODEL_STEP,
        "files.probed",
        "guard.intervened",
        *MODEL_STEP,
        "tool.requested",
        "tool.started",
        "tool.completed",
        "workspace.snapshotted",
        *MODEL_STEP,
        "run.completed",
    ]
    assert await kit.of(FilesProbed) == [
        FilesProbed(names=("answer.txt",), missing=("answer.txt",))
    ]
    note = kit.steps.transcripts[1][-1]
    assert isinstance(note, HarnessNote)
    assert note.text.startswith("The request names `answer.txt`, and no file exists at that")
    assert kit.sandboxes.sandbox.stats == ["answer.txt"]  # looked for once
    done = await finished(kit)
    assert (done.status, done.final_text) == ("completed", "Wrote it.")


async def test_a_model_that_answers_again_without_the_file_completes_the_run() -> None:
    kit = await named([step(text="8"), step(text="The sum is 8.")])

    assert [note.kind for note in await kit.of(GuardIntervened)] == ["missing_file"]
    assert len(await kit.of(FilesProbed)) == 1
    done = await finished(kit)
    assert (done.status, done.final_text) == ("completed", "The sum is 8.")


async def test_a_named_file_that_is_there_lets_the_checks_run_at_once() -> None:
    kit = await named([step(text="Done.")], files=["answer.txt"], checks=[TESTS])

    assert (await kit.types())[4:] == [
        *MODEL_STEP,
        "files.probed",
        "check.completed",
        "run.completed",
    ]
    assert await kit.of(FilesProbed) == [FilesProbed(names=("answer.txt",))]


async def test_the_note_names_a_file_of_the_same_name_in_another_folder() -> None:
    kit = await named(
        [step(text="Done."), step(text="Done.")],
        "Create `SHA256SUMS` for the files in release.",
        files=["release/SHA256SUMS"],
    )
    (note,) = await kit.of(GuardIntervened)
    assert note.note == (
        "The request names `SHA256SUMS`, and no file exists at that path in the workspace. "
        "A file of that name exists at `release/SHA256SUMS`. If the request asks for that "
        "file, create it now. Then give your final answer again."
    )


@pytest.mark.parametrize(
    "config",
    [
        SessionConfig(),  # the workspace listing shows `a.py` and `b.py`
        quiet(Features(env_brief=False, named_files=False)),
        quiet(budgets=Budgets(max_steps=1)),
    ],
    ids=["all-known", "switched-off", "no-step-left"],
)
async def test_no_look_when_the_files_are_known_the_switch_is_off_or_no_step_is_left(
    config: SessionConfig,
) -> None:
    kit = await named([step(text="Done.")], "Fix `a.py` and `b.py`.", config=config)

    assert "files.probed" not in await kit.types()
    assert kit.sandboxes.sandbox.stats == []
    assert (await finished(kit)).status == "completed"


async def test_a_look_the_sandbox_could_not_make_finds_nothing_missing_and_is_logged(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def down(session_id: str, tenant_id: str) -> FakeSandbox:
        raise SandboxUnavailable("the Docker daemon is not running")

    kit = await Kit([step(text="8")]).open()
    monkeypatch.setattr(kit.sandboxes, "get", down)
    await kit.say(ASKED)
    await kit.drive()

    assert await kit.of(FilesProbed) == [FilesProbed(names=("answer.txt",))]
    logged = [r for r in caplog.records if "request names could not be looked" in r.getMessage()]
    assert [record.levelname for record in logged] == ["ERROR"]
    assert (await finished(kit)).status == "completed"


# ---- model faults


async def test_a_retryable_fault_is_recorded_and_retried_with_backoff() -> None:
    kit = await driven([overloaded, overloaded, step(text="Here now.")])

    assert (await kit.types())[4:] == [
        "model.requested",
        "model.failed",
        "model.requested",
        "model.failed",
        *MODEL_STEP,
        "run.completed",
    ]
    assert (await kit.of(ModelFailed))[0].error == ErrorInfo(
        kind="http_503", message="the model server is loading", retryable=True
    )
    assert kit.sleeps == [0.5, 1.0]
    assert [request.step for request in await kit.of(ModelRequested)] == [1, 1, 1]
    assert (await finished(kit)).status == "completed"


async def test_without_a_retry_window_the_run_fails_after_three_retries() -> None:
    kit = await Kit([overloaded] * 4, models=models(retry_window_s=0)).open()
    await kit.say("go")
    await kit.drive()
    assert kit.sleeps == [0.5, 1.0, 2.0]
    assert len(await kit.of(ModelFailed)) == 4
    done = await finished(kit)
    assert done.error is not None
    assert (done.status, done.error.kind) == ("failed", "http_503")


async def test_a_fault_that_cannot_be_retried_fails_the_run_at_once() -> None:
    def rejected(transcript: Sequence[TranscriptItem]) -> Step:
        raise ModelError("http_400", "the request is malformed", retryable=False)

    kit = await driven([rejected])
    assert kit.sleeps == []
    done = await finished(kit)
    assert done.error == ErrorInfo(kind="http_400", message="the request is malformed")
    assert done.status == "failed"


async def test_an_error_the_model_layer_did_not_classify_is_a_bug_and_ends_the_drive() -> None:
    def broken(transcript: Sequence[TranscriptItem]) -> Step:
        raise KeyError("usage")

    kit = await Kit([broken]).open()
    await kit.say("go")

    with pytest.raises(KeyError):
        await kit.drive()

    assert await kit.of(ModelFailed) == []


async def test_a_drive_that_the_store_breaks_off_tells_what_broke_it(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The engine then asks the same store whether the session was deleted, which fails too."""
    kit = await Kit([]).open()
    await kit.say("go")

    async def down(*_: object, **__: object) -> None:
        raise ConnectionError("no answer")

    async def goes_down(*_: object, **__: object) -> None:
        monkeypatch.setattr(kit.store, "get_session", down)
        raise ConnectionError("the append got no answer")

    monkeypatch.setattr(kit.store, "append", goes_down)

    with pytest.raises(ConnectionError, match="the append got no answer"):
        await kit.drive()

    assert "could not look after a session whose drive broke off" in caplog.text


async def test_a_model_server_that_cannot_be_probed_is_a_fault_like_any_other() -> None:
    class Unreachable(NullModelClient):
        async def capabilities(self) -> Capabilities:
            raise ModelError("connection", "the model server is unreachable", retryable=True)

    kit = await Kit([], models=models(client=Unreachable(), retry_window_s=0)).open()
    await kit.say("go")
    await kit.drive()

    assert kit.sleeps == [0.5, 1.0, 2.0]
    done = await finished(kit)
    assert done.error is not None
    assert (done.status, done.error.kind) == ("failed", "connection")


async def test_a_full_inference_queue_is_a_retryable_fault() -> None:
    scheduler = FakeScheduler(queue_full=1)
    kit = await Kit([step(text="Got a slot.")], scheduler=scheduler).open()
    await kit.say("go")
    await kit.drive()

    (refused,) = await kit.of(ModelFailed)
    assert refused.error == ErrorInfo(
        kind="queue_full", message="inference queue is full", retryable=True
    )
    assert kit.sleeps == [0.5]
    assert len(scheduler.leases) == 2
    assert (await finished(kit)).status == "completed"


async def test_a_session_whose_model_is_not_configured_fails_its_run() -> None:
    kit = await driven([], quiet(model="gone"))
    assert (await kit.types())[4:] == ["model.failed", "run.completed"]
    done = await finished(kit)
    assert done.error is not None
    assert (done.status, done.error.kind) == ("failed", "unknown_model")


# ---- what a model call leaves behind


async def test_live_output_goes_to_the_bus_and_every_append_is_announced() -> None:
    kit = await Kit([step(text="Hello.")]).open()
    await kit.say("hi")

    async with kit.bus.subscribe(kit.session_id) as items:
        await kit.drive()
        seen = [await anext(items) for _ in range(6)]

    call_id = (await kit.of(ModelRequested))[0].call_id
    assert seen == [
        Appended(seq=4),
        Appended(seq=5),
        Delta(kind="text", call_id=call_id, text="Hello."),
        Delta(kind="status", call_id=call_id, text="done"),
        Appended(seq=6),
        Appended(seq=7),
    ]
    assert list(await kit.bus.inflight(kit.session_id)) == []


def one_slot() -> tuple[SlotScheduler, StaticModels]:
    """The real scheduler over a model endpoint that serves one call at a time."""
    endpoint = EndpointConfig(name="default", base_url="http://unused", model="test", slots=1)
    registry = StaticModels({"default": (endpoint, NullModelClient())})
    return SlotScheduler([endpoint], registry, max_queue=8), registry


async def take(items: AsyncIterator[BusItem], count: int) -> list[BusItem]:
    async with asyncio.timeout(1):
        return [await anext(items) for _ in range(count)]


async def test_a_model_call_that_waits_for_a_slot_says_so_and_says_when_it_has_one() -> None:
    scheduler, registry = one_slot()
    kit = await Kit([step(text="Hello.")], models=registry, scheduler=scheduler).open()
    await kit.say("hi")

    async with kit.bus.subscribe(kit.session_id) as items:
        async with scheduler.lease(endpoint="default", session_id="other", tenant_id="other"):
            driving = asyncio.create_task(kit.drive())
            *_, waiting = await take(items, 3)
            call_id = (await kit.of(ModelRequested))[0].call_id
            assert waiting == Delta(kind="status", call_id=call_id, text="queued", ahead=0)
            # What a reader is told who opens the stream only now.
            assert list(await kit.bus.inflight(kit.session_id)) == [waiting]
            assert await kit.of(ModelCompleted) == []
        await asyncio.wait_for(driving, 1)
        after = await take(items, 5)

    assert after == [
        Delta(kind="status", call_id=call_id, text="started"),
        Delta(kind="text", call_id=call_id, text="Hello."),
        Delta(kind="status", call_id=call_id, text="done"),
        Appended(seq=6),
        Appended(seq=7),
    ]
    assert list(await kit.bus.inflight(kit.session_id)) == []
    assert (await finished(kit)).status == "completed"


async def test_a_model_call_that_finds_a_slot_free_says_nothing_about_waiting() -> None:
    scheduler, registry = one_slot()
    kit = await Kit([step(text="Hello.")], models=registry, scheduler=scheduler).open()
    await kit.say("hi")

    async with kit.bus.subscribe(kit.session_id) as items:
        await kit.drive()
        seen = await take(items, 6)

    call_id = (await kit.of(ModelRequested))[0].call_id
    assert [item for item in seen if isinstance(item, Delta)] == [
        Delta(kind="text", call_id=call_id, text="Hello."),
        Delta(kind="status", call_id=call_id, text="done"),
    ]


async def test_a_cancel_while_the_call_waits_for_a_slot_takes_it_out_of_the_queue() -> None:
    scheduler, registry = one_slot()
    kit = await Kit([step(text="never said")], models=registry, scheduler=scheduler).open()
    await kit.say("hi")

    async with (
        kit.bus.subscribe(kit.session_id) as items,
        scheduler.lease(endpoint="default", session_id="other", tenant_id="other"),
    ):
        driving = asyncio.create_task(kit.drive())
        *_, waiting = await take(items, 3)
        assert isinstance(waiting, Delta)
        assert (waiting.text, waiting.ahead) == ("queued", 0)

        await kit.send(CancelRequested())
        await asyncio.wait_for(driving, 1)

        stats = scheduler.stats()["default"]
        assert isinstance(stats, dict)
        assert (stats["running"], stats["waiting"]) == (1, 0)
        assert list(await kit.bus.inflight(kit.session_id)) == []
    assert kit.steps.offered == []  # the model was never called
    assert (await finished(kit)).status == "cancelled"


@pytest.mark.parametrize(
    ("cached_tokens", "slots", "cache"), [(12, 2, "hit"), (0, 2, "miss"), (0, None, "n/a")]
)
async def test_a_completed_call_records_its_slot_timing_and_cache_outcome(
    cached_tokens: int, slots: int | None, cache: str
) -> None:
    usage = Usage(prompt_tokens=20, completion_tokens=2, cached_tokens=cached_tokens)
    answer = Step(text="ok", usage=usage, ttft_ms=30, total_ms=90, raw='{"final": "ok"}')
    scheduler = FakeScheduler(slot_id=3, queue_ms=12.5)
    kit = await Kit([answer], models=models(slots=slots), scheduler=scheduler).open()
    await kit.say("go")
    await kit.drive()

    (completed,) = await kit.of(ModelCompleted)
    assert (completed.slot, completed.cache, completed.usage) == (3, cache, usage)
    assert completed.timing == Timing(queue_ms=12.5, ttft_ms=30, total_ms=90)
    assert completed.raw == '{"final": "ok"}'
    session = await kit.store.get_session(kit.session_id)
    assert session is not None
    assert scheduler.leases == [("default", kit.session_id, session.tenant_id)]


# ---- the environment brief


async def test_the_first_run_begins_with_a_workspace_listing_made_by_the_harness() -> None:
    kit = await Kit([step(text="I see two files."), step(text="Still two.")]).open(SessionConfig())
    await kit.say("what is here?")
    await kit.drive()

    assert (await kit.types())[4:] == [
        "tool.requested",
        "tool.started",
        "tool.completed",
        *MODEL_STEP,
        "run.completed",
    ]
    (listing,) = await kit.of(ToolRequested)
    assert (listing.origin, listing.decision, listing.call.name) == (
        "harness",
        "allow",
        "list_files",
    )
    assert listing.call.args == {"path": ".", "depth": 2}
    assert kit.steps.transcripts[0] == (
        UserTurn(message_id="m1", text="what is here?"),
        AssistantStep(call_id=listing.call.call_id, calls=(listing.call,)),
        ToolOutcome(call_id=listing.call.call_id, name="list_files", ok=True, output="a.py\nb.py"),
    )
    assert (await kit.state()).refs == {"file": ("a.py", "b.py")}

    await kit.say("and now?")
    await kit.drive()
    assert len(await kit.of(ToolRequested)) == 1


async def test_no_listing_when_the_brief_is_switched_off() -> None:
    kit = await driven([step(text="Hello.")], quiet(Features(env_brief=False)))
    assert await kit.of(ToolRequested) == []


@pytest.mark.parametrize("whole", [True, False])
async def test_the_listing_and_the_models_calls_see_the_sessions_switches(whole: bool) -> None:
    """`list_files` shows a small tree whole with features.full_listing, the brief's call too."""
    seen: list[bool] = []

    async def listing(args: Mapping[str, JsonValue], ctx: ToolContext) -> ToolOutput:
        seen.append(ctx.features.full_listing)
        return ToolOutput(ok=True, output="a.py")

    script = [step(call("c1", "list_files", path=".")), step(text="One file.")]
    config = SessionConfig(features=Features(full_listing=whole))
    kit = await Kit(script, tools=standard_tools(list_files=listing)).open(config)
    await kit.say("what is here?")
    await kit.drive()

    assert [r.origin for r in await kit.of(ToolRequested)] == ["harness", "model"]
    assert seen == [whole, whole]


# ---- leases, conflicts and crashes


async def test_losing_the_lease_mid_run_stops_all_writes() -> None:
    async def read(args: Mapping[str, JsonValue], ctx: ToolContext) -> ToolOutput:
        kit.clock.elapsed += 60  # the lease runs out while the tool works
        assert await kit.store.claim("w2", lease_s=30) == [kit.session_id]
        return ToolOutput(ok=True, output="contents")

    script = [step(call("c1", "read_file", path="a.py")), step(text="never said")]
    kit = await Kit(script, tools=standard_tools(read_file=read)).open()
    await kit.say("go")

    async with kit.bus.subscribe(kit.session_id) as items:
        result = await kit.drive()
        await kit.bus.publish(kit.session_id, Appended(seq=0))
        announced = []
        while (item := await anext(items)) != Appended(seq=0):
            announced.append(item)

    assert result == DriveResult(outcome="lost_lease", seen_seq=8)
    assert (await kit.types())[4:] == [*MODEL_STEP, "tool.requested", "tool.started"]
    assert announced[-1] == Appended(seq=8)
    assert len(kit.steps.transcripts) == 1


async def test_input_that_arrives_between_two_appends_is_folded_in_and_nothing_is_lost() -> None:
    async def read(args: Mapping[str, JsonValue], ctx: ToolContext) -> ToolOutput:
        # Not announced on the bus: the engine only finds out when its next append conflicts.
        await kit.say("use tabs", delivery="next_step", announce=False)
        return ToolOutput(ok=True, output="contents")

    script = [step(call("c1", "read_file", path="a.py")), step(text="With tabs.")]
    kit = await Kit(script, tools=standard_tools(read_file=read)).open()
    await kit.say("format it")
    result = await kit.drive()

    assert await kit.types() == [
        *OPENING,
        *MODEL_STEP,
        "tool.requested",
        "tool.started",
        "user.message",
        "tool.completed",
        "message.delivered",
        *MODEL_STEP,
        "run.completed",
    ]
    assert kit.tools.ran == ["c1"]
    assert [event.seq for event in await kit.events()] == list(range(1, 15))
    assert kit.steps.transcripts[1] == (
        UserTurn(message_id="m1", text="format it"),
        AssistantStep(
            call_id=(await kit.of(ModelCompleted))[0].call_id,
            calls=(call("c1", "read_file", path="a.py").call,),
        ),
        ToolOutcome(call_id="c1", name="read_file", ok=True, output="contents"),
        UserTurn(message_id="m2", text="use tabs"),
    )
    assert result == DriveResult(outcome="idle", seen_seq=14)


async def test_a_crash_during_a_tool_that_is_not_idempotent_is_reported_not_repeated() -> None:
    entered = asyncio.Event()

    async def deploy(args: Mapping[str, JsonValue], ctx: ToolContext) -> ToolOutput:
        entered.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    script = [step(call("c1", "run", command="deploy")), step(text="I will check what happened.")]
    kit = await Kit(script, tools=standard_tools(run=deploy)).open()
    await kit.say("deploy")
    await kit.store.claim("w1", lease_s=30)
    crashing = asyncio.create_task(kit.engine.drive(kit.session_id, worker_id="w1"))
    await entered.wait()
    crashing.cancel()  # the worker dies while the tool runs
    with pytest.raises(asyncio.CancelledError):
        await crashing
    kit.clock.elapsed += 60  # and its lease runs out

    await kit.drive("w2")

    assert kit.tools.ran == ["c1"]
    assert await kit.of(ToolStarted) == [ToolStarted(call_id="c1", attempt=1)]
    (closed,) = await kit.of(ToolCompleted)
    assert closed.error is not None
    assert closed.error.kind == "interrupted"
    assert kit.steps.transcripts[1][-1] == ToolOutcome(
        call_id="c1", name="run", ok=False, output=closed.error.message
    )
    assert (await finished(kit)).status == "completed"


async def test_a_crash_during_an_idempotent_tool_runs_it_again_as_a_second_attempt() -> None:
    entered = asyncio.Event()

    async def read(args: Mapping[str, JsonValue], ctx: ToolContext) -> ToolOutput:
        if not entered.is_set():
            entered.set()
            await asyncio.Event().wait()
        return ToolOutput(ok=True, output="contents")

    script = [step(call("c1", "read_file", path="a.py")), step(text="Read it.")]
    kit = await Kit(script, tools=standard_tools(read_file=read)).open()
    await kit.say("read")
    await kit.store.claim("w1", lease_s=30)
    crashing = asyncio.create_task(kit.engine.drive(kit.session_id, worker_id="w1"))
    await entered.wait()
    crashing.cancel()
    with pytest.raises(asyncio.CancelledError):
        await crashing
    kit.clock.elapsed += 60

    await kit.drive("w2")

    assert [started.attempt for started in await kit.of(ToolStarted)] == [1, 2]
    assert kit.tools.ran == ["c1", "c1"]
    assert [(c.call_id, c.ok) for c in await kit.of(ToolCompleted)] == [("c1", True)]
    assert (await finished(kit)).status == "completed"


# ---- a long session


class RenderedWhere(ScriptedStepRunner):
    """Notes the thread each request was rendered on."""

    def __init__(self, steps: Sequence[ScriptedStep]) -> None:
        super().__init__(steps)
        self.threads: list[int] = []

    def prepare(
        self,
        *,
        endpoint: EndpointConfig,
        capabilities: Capabilities,
        config: SessionConfig,
        transcript: Sequence[TranscriptItem],
        tools: Sequence[ToolSpec],
        refs: RefTable,
        chars_per_token: float,
        final_only: bool = False,
        delegated: bool = False,
    ) -> PreparedStep:
        self.threads.append(threading.get_ident())
        return super().prepare(
            endpoint=endpoint,
            capabilities=capabilities,
            config=config,
            transcript=transcript,
            tools=tools,
            refs=refs,
            chars_per_token=chars_per_token,
            final_only=final_only,
            delegated=delegated,
        )


async def test_the_request_for_a_long_transcript_is_rendered_off_the_event_loop() -> None:
    """Rendering takes time in proportion to the transcript, and every other session of the
    process waits for the event loop meanwhile."""
    steps = RenderedWhere([step(text="Hello."), step(text="Hello again.")])
    kit = await Kit(steps, models=models(context_window=1_000_000)).open()
    await kit.say("hi")
    await kit.drive()
    earlier_turns: list[EventData] = []
    for n in range(300):
        earlier_turns += [
            UserMessage(message_id=f"old{n}", text="and another thing"),
            RunStarted(run_id=f"old{n}"),
            MessageDelivered(message_id=f"old{n}"),
            RunCompleted(run_id=f"old{n}", status="completed"),
        ]
    await kit.store.append(kit.session_id, earlier_turns)

    await kit.say("hi again")
    result = await kit.drive()

    here = threading.get_ident()
    assert result.outcome == "idle"
    assert len(steps.transcripts[-1]) == 303
    assert steps.threads[0] == here
    assert steps.threads[-1] != here
