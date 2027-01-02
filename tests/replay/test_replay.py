"""Replay against logs the real engine recorded: scripted model, real tools, process sandbox."""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

import pytest

from singletree import cli
from singletree.actions import prompt
from singletree.actions.schema import MAX_FORCED_ANSWER_CHARS
from singletree.config import EndpointConfig, MemoryConfig, SandboxConfig, ServerConfig
from singletree.events import (
    Appended,
    ApprovalResolved,
    CancelRequested,
    Check,
    ContextCompacted,
    Delegable,
    Event,
    Features,
    FilesProbed,
    GuardIntervened,
    MemoryShown,
    ModelCompleted,
    ModelFailed,
    ModelRequested,
    RunCompleted,
    SessionConfig,
    SessionCreated,
    ToolCompleted,
    ToolRequested,
    ToolStarted,
    UserMessage,
    WorkspaceSnapshotted,
)
from singletree.protocols import (
    DeltaSink,
    ModelError,
    ModelRequest,
    ModelResult,
    RawToolCall,
    SandboxError,
)
from singletree.replay import Divergence, RecordingError, replay
from singletree.runtime import Runtime, build_runtime
from singletree.tools import files

WORKER = "recorder"
# A real model's session with a forced answer, recorded before such an answer was marked as cut.
UNMARKED = Path(__file__).with_name("recorded") / "forced-answer.jsonl"
# Two runs that called the tools of an MCP server, `tests/mcpclient/demo_server.py`.
WITH_MCP = Path(__file__).with_name("recorded") / "mcp-tools.jsonl"
# Two delegations with the scripted model: a sub-agent that writes a file, and one that tries to
# delegate in turn.
DELEGATED = Path(__file__).with_name("recorded") / "delegation.jsonl"
# A session that used both web tools, recorded with a scripted model and a faked web.
WEB = Path(__file__).with_name("recorded") / "web.jsonl"
# A session with memory: shown a note at its start, then one `remember` and one `recall`.
NOTED = Path(__file__).with_name("recorded") / "memory.jsonl"
WRITE = '!tool write_file {"path": "notes.txt", "content": "one\\n"}'
READ = '!tool read_file {"path": "notes.txt"}'


@dataclass
class Recorder:
    """A real runtime whose one session the test drives by hand, to record its log."""

    runtime: Runtime
    session_id: str
    workspace: Path
    sent: int = 0

    async def send(self, text: str, *, checks: tuple[Check, ...] = ()) -> None:
        self.sent += 1
        message = UserMessage(message_id=f"m{self.sent}", text=text, checks=checks)
        await self.runtime.store.append(self.session_id, [message], wake=True)

    async def drive(self) -> None:
        await self.runtime.store.claim(WORKER, lease_s=600)
        await self.runtime.engine.drive(self.session_id, worker_id=WORKER)

    async def run(self, text: str, *, checks: tuple[Check, ...] = ()) -> None:
        await self.send(text, checks=checks)
        await self.drive()

    async def log(self) -> list[Event]:
        return await self.runtime.store.read(self.session_id)

    async def reaches(self, kind: type, count: int) -> None:
        """Wait until the log holds this many events of a type."""

        async def reached() -> bool:
            return len([e for e in await self.log() if isinstance(e.data, kind)]) >= count

        await until(reached)


async def until(holds: Callable[[], Awaitable[bool]]) -> None:
    deadline = time.monotonic() + 60
    while not await holds():
        assert time.monotonic() < deadline, "the condition never became true"
        await asyncio.sleep(0.01)


def scripted(name: str = "default", **fields: object) -> EndpointConfig:
    return EndpointConfig(
        name=name, base_url="http://unused", model="scripted", backend="scripted", **fields
    )


@contextlib.asynccontextmanager
async def recording(
    directory: Path,
    config: SessionConfig | None = None,
    *,
    endpoints: Sequence[EndpointConfig] = (),
    context_window: int | None = None,
    memory: bool = False,
) -> AsyncIterator[Recorder]:
    runtime = await build_runtime(
        ServerConfig(
            database_url="memory://",
            endpoints=tuple(endpoints) or (scripted(context_window=context_window),),
            sandbox=SandboxConfig(driver="unsafe-process", root=directory / "workspaces"),
            memory=MemoryConfig(enabled=memory),
        )
    )
    try:
        tenant = await runtime.store.create_tenant("recorder")
        session = await runtime.store.create_session(tenant.id, config or SessionConfig())
        yield Recorder(runtime, session.id, directory / "workspaces" / session.id)
    finally:
        await runtime.close()


async def recorded(
    directory: Path, *messages: str, config: SessionConfig | None = None
) -> list[Event]:
    """The log of a session that was sent these messages, one run each."""
    async with recording(directory, config) as recorder:
        for text in messages:
            await recorder.run(text)
        return await recorder.log()


def edited(events: list[Event], seq: int, **changes: object) -> list[Event]:
    """The log with fields of one event's payload changed, as an editor would change a file."""
    event = events[seq - 1]
    data = type(event.data).model_validate({**event.data.model_dump(), **changes})
    return [*events[: seq - 1], event.model_copy(update={"data": data}), *events[seq:]]


def seq_of(events: list[Event], kind: type, nth: int = 1) -> int:
    return [event.seq for event in events if isinstance(event.data, kind)][nth - 1]


@pytest.mark.parametrize(("wanted", "used"), [("auto", "json"), ("native", "native")])
async def test_a_recorded_session_replays_identically(
    tmp_path: Path, wanted: str, used: str
) -> None:
    config = SessionConfig(features=Features(protocol=wanted))
    events = await recorded(tmp_path, WRITE, READ, "!say thanks", config=config)
    assert {e.data.protocol for e in events if isinstance(e.data, ModelRequested)} == {used}

    report = await replay(events)

    assert report.identical, report.describe()
    assert report.events == len(events)
    assert report.describe() == f"identical: the engine reproduced all {len(events)} events"


async def test_approvals_denials_checks_and_refused_calls_replay_identically(
    tmp_path: Path,
) -> None:
    failing = Check(name="exists", command="test -f missing.txt")
    async with recording(tmp_path, SessionConfig(permission_mode="ask")) as recorder:
        await recorder.run(WRITE)  # stops to ask
        call_id = (await recorder.log())[-1].data.call_id
        denied = ApprovalResolved(call_id=call_id, decision="deny", note="not now")
        await recorder.runtime.store.append(recorder.session_id, [denied], wake=True)
        await recorder.drive()
        await recorder.run("!say done", checks=(failing,))
        await recorder.run('!tool write_file {"path": ".singletree/x", "content": "x"}')
        await recorder.run("!tool read_file {not json")
        events = await recorder.log()
    guards = [e.data.kind for e in events if isinstance(e.data, GuardIntervened)]
    assert guards.count("check_failed") == 2
    assert "empty_output" in guards  # the reply that was not JSON

    report = await replay(events)

    assert report.identical, report.describe()


async def test_a_look_for_the_files_a_request_names_replays_without_a_workspace(
    tmp_path: Path,
) -> None:
    written = '!tool write_file {"path": "release/SHA256SUMS", "content": "x\\n"}'
    events = await recorded(tmp_path, written, "!say Done. Create `SHA256SUMS` and `answer.txt`.")
    (probed,) = [e.data for e in events if isinstance(e.data, FilesProbed)]
    assert probed == FilesProbed(
        names=("SHA256SUMS", "answer.txt"),
        missing=("SHA256SUMS", "answer.txt"),
        found={"SHA256SUMS": ("release/SHA256SUMS",)},
    )
    assert [e.data.kind for e in events if isinstance(e.data, GuardIntervened)] == ["missing_file"]

    report = await replay(events)

    assert report.identical, report.describe()


@pytest.mark.parametrize("protocol", ["auto", "native"])
async def test_a_session_made_to_answer_without_tools_replays_identically(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, protocol: str
) -> None:
    """The model reads one file for as long as it is offered a tool. The second stall note
    takes the tools away, and the replay has to leave them out of that request as well."""
    read = json.dumps({"path": "notes.txt"})
    sent: list[ModelRequest] = []

    async def rereading(request: ModelRequest, *, on_delta: DeltaSink | None = None) -> ModelResult:
        sent.append(request)
        schema = request.response_schema
        if request.tools:
            again = RawToolCall(call_id="call_0", name="read_file", arguments=read)
            return ModelResult(tool_calls=(again,), finish_reason="tool_calls")
        if schema is not None and len(schema["oneOf"]) > 1:
            return ModelResult(
                text=f'{{"thought": "Once more.", "tool": "read_file", "args": {read}}}'
            )
        if schema is not None:
            return ModelResult(text='{"thought": "No tools left.", "final": "It says: one"}')
        return ModelResult(text="It says: one")

    config = SessionConfig(features=Features(protocol=protocol))
    async with recording(tmp_path, config) as recorder:
        await recorder.run(WRITE)
        _, client = recorder.runtime.models.get("default")
        monkeypatch.setattr(client, "complete", rereading)
        await recorder.run("What does notes.txt say?")
        events = await recorder.log()
    notes = [e.data.detail for e in events if isinstance(e.data, GuardIntervened)]
    assert notes == [{"trigger": 1}, {"trigger": 2, "final_only": True}]
    requests = [e.data for e in events if isinstance(e.data, ModelRequested)]
    assert requests[-1].tools_digest != requests[-2].tools_digest
    assert (events[-1].data.status, events[-1].data.final_text) == ("completed", "It says: one")
    # What the model server has cached from the step before is the beginning of this request.
    before, answer = sent[-2:]
    assert answer.messages[: len(before.messages)] == before.messages
    if protocol == "auto":
        assert requests[-1].system_digest == requests[-2].system_digest
        assert '"name": "read_file"' in answer.messages[0].content

    report = await replay(events)

    assert report.identical, report.describe()


async def test_a_forced_answer_recorded_as_cut_replays_identically(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    read = json.dumps({"path": "notes.txt"})
    final = json.dumps({"thought": "No tools left.", "final": "x" * MAX_FORCED_ANSWER_CHARS})

    async def rereading(request: ModelRequest, *, on_delta: DeltaSink | None = None) -> ModelResult:
        schema = request.response_schema
        assert schema is not None
        if len(schema["oneOf"]) == 1:
            return ModelResult(text=final)
        return ModelResult(text=f'{{"thought": "Once more.", "tool": "read_file", "args": {read}}}')

    async with recording(tmp_path) as recorder:
        await recorder.run(WRITE)
        _, client = recorder.runtime.models.get("default")
        monkeypatch.setattr(client, "complete", rereading)
        await recorder.run("What does notes.txt say?")
        events = await recorder.log()
    answer = [e.data for e in events if isinstance(e.data, ModelCompleted)][-1]
    assert answer.finish_reason == "length"

    report = await replay(events)

    assert report.identical, report.describe()


async def test_a_forced_answer_recorded_before_the_mark_replays_identically() -> None:
    """A replay hands the recorded step back, so the old `stop` stays as it is."""
    events = [Event.model_validate_json(line) for line in UNMARKED.read_text().splitlines()]
    answer = [e.data for e in events if isinstance(e.data, ModelCompleted)][-1]
    assert (len(answer.text), answer.finish_reason) == (MAX_FORCED_ANSWER_CHARS, "stop")

    report = await replay(events)

    assert report.identical, report.describe()


async def test_a_log_from_before_the_later_switches_replays_with_them_off() -> None:
    """With `stall_hint` on, the two stall notes of this log would be written otherwise."""
    events = [Event.model_validate_json(line) for line in UNMARKED.read_text().splitlines()]
    created = events[0].data
    assert isinstance(created, SessionCreated)
    features = created.config.features
    assert (features.repeat_guard, features.stall_hint) == (False, False)
    assert (features.full_listing, features.match_context) == (False, False)
    hinted = features.model_copy(update={"stall_hint": True})
    on = edited(events, 1, config=created.config.model_copy(update={"features": hinted}))

    assert (await replay(events)).identical
    assert not (await replay(on)).identical


async def test_a_cycle_of_reads_gets_a_note_naming_the_unused_tools_and_replays_identically(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The model reads one file three ways in turn, as long as it is offered tools. No call
    repeats the one before it, so only the rule for repeats not in a row sees the loop."""
    steps = 0

    async def cycling(request: ModelRequest, *, on_delta: DeltaSink | None = None) -> ModelResult:
        nonlocal steps
        if not request.tools:
            return ModelResult(text="It says: one")
        steps += 1
        read = json.dumps({"path": "notes.txt", "max_lines": 10 + steps % 3})
        again = RawToolCall(call_id="call_0", name="read_file", arguments=read)
        return ModelResult(tool_calls=(again,), finish_reason="tool_calls")

    async with recording(tmp_path, SessionConfig(features=Features(protocol="native"))) as rec:
        await rec.run(WRITE)
        _, client = rec.runtime.models.get("default")
        monkeypatch.setattr(client, "complete", cycling)
        await rec.run("What does notes.txt say?")
        log = await rec.log()
    notes = [e.data for e in log if isinstance(e.data, GuardIntervened)]
    assert [note.detail for note in notes] == [{"trigger": 1}, {"trigger": 2, "final_only": True}]
    assert notes[0].note == (
        "None of your last 6 tool calls gave anything new: each one repeated an earlier call and "
        "got the same result as before. That is not making progress. You have not used "
        "`list_files`, `search`, `write_file`, `edit_file` or `run` in this run yet."
    )
    assert steps == 15  # three new reads, six repeats, a note, six more
    stored = [Event.model_validate_json(event.model_dump_json()) for event in log]

    report = await replay(stored)

    assert report.identical, report.describe()


async def test_a_recorded_session_that_used_mcp_tools_replays_with_no_server() -> None:
    events = [Event.model_validate_json(line) for line in WITH_MCP.read_text().splitlines()]
    called = [e.data.call.name for e in events if isinstance(e.data, ToolRequested)]
    assert {"demo_echo", "demo_note"} <= set(called)

    report = await replay(events)

    assert report.identical, report.describe()


def delegate(task: str) -> str:
    return f"!tool delegate {json.dumps({'task': task})}"


async def test_a_recorded_delegation_replays_identically() -> None:
    events = [Event.model_validate_json(line) for line in DELEGATED.read_text().splitlines()]
    nested = [e.data for e in events if isinstance(e.data, Delegable) and e.data.delegation]
    assert len({data.delegation for data in nested}) == 2
    refused = [d.error for d in nested if isinstance(d, ToolCompleted) and not d.ok]
    assert [error.kind for error in refused if error] == ["no_nesting"]

    report = await replay(events)

    assert report.identical, report.describe()


async def test_a_sub_agents_long_answer_is_cut_saved_and_replayed_as_it_was(
    tmp_path: Path,
) -> None:
    config = SessionConfig(
        features=Features(subagents=True), budgets={"max_tool_output_chars": 400}
    )
    answer = "word " * 200

    async with recording(tmp_path, config) as recorder:
        await recorder.run(delegate(f"!say {answer}"))
        events = await recorder.log()
        (result,) = [
            e.data for e in events if isinstance(e.data, ToolCompleted) and e.data.truncated
        ]
        assert result.full_output_path is not None
        saved = (recorder.workspace / result.full_output_path).read_text()

    assert saved.strip() == answer.strip()
    assert result.delegation is None
    assert len(result.output) < len(saved)
    requests = [e.data for e in events if isinstance(e.data, ToolRequested)]
    assert [r.call.args for r in requests if r.call.name == "delegate"] == [
        {"task": f"!say {answer}"}
    ]
    report = await replay(events)
    assert report.identical, report.describe()


async def test_a_recorded_session_that_used_the_web_replays_without_one() -> None:
    events = [Event.model_validate_json(line) for line in WEB.read_text().splitlines()]
    ok = {e.data.call_id: e.data.ok for e in events if isinstance(e.data, ToolCompleted)}
    used = [
        (e.data.call.name, ok[e.data.call.call_id])
        for e in events
        if isinstance(e.data, ToolRequested) and e.data.origin == "model"
    ]
    assert used == [
        ("web_fetch", True),
        ("web_fetch", True),
        ("web_fetch", False),  # an address the session had not seen
        ("web_search", True),
        ("web_fetch", True),
    ]

    report = await replay(events)

    assert report.identical, report.describe()


async def test_a_message_that_gives_the_tools_back_replays_identically(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The second stall note takes the tools away. The user interrupts that step, and the step
    after it is offered the tools again: the replay has to make each request as it was made."""
    read = json.dumps({"path": "notes.txt"})
    answer_asked_for = asyncio.Event()

    async def rereading(request: ModelRequest, *, on_delta: DeltaSink | None = None) -> ModelResult:
        schema = request.response_schema
        assert schema is not None
        if len(schema["oneOf"]) == 1:
            answer_asked_for.set()
            await asyncio.Event().wait()  # until the interrupt cancels the call
        if "Never mind" in request.messages[-1].content:
            return ModelResult(text='{"thought": "A new instruction.", "final": "As you wish."}')
        return ModelResult(text=f'{{"thought": "Once more.", "tool": "read_file", "args": {read}}}')

    async with recording(tmp_path) as recorder:
        await recorder.run(WRITE)
        _, client = recorder.runtime.models.get("default")
        monkeypatch.setattr(client, "complete", rereading)
        await recorder.send("What does notes.txt say?")
        drive = asyncio.create_task(recorder.drive())
        await asyncio.wait_for(answer_asked_for.wait(), 60)
        interrupt = UserMessage(message_id="m3", text="Never mind that.", delivery="interrupt")
        stored = await recorder.runtime.store.append(recorder.session_id, [interrupt], wake=True)
        await recorder.runtime.bus.publish(recorder.session_id, Appended(seq=stored[-1].seq))
        await drive
        events = await recorder.log()
    notes = [e.data.detail for e in events if isinstance(e.data, GuardIntervened)]
    assert notes == [{"trigger": 1}, {"trigger": 2, "final_only": True}]
    assert [e.data.error.kind for e in events if isinstance(e.data, ModelFailed)] == ["interrupted"]
    *_, before, without_tools, after = (
        e.data.tools_digest for e in events if isinstance(e.data, ModelRequested)
    )
    assert before == after != without_tools
    assert (events[-1].data.status, events[-1].data.final_text) == ("completed", "As you wish.")

    report = await replay(events)

    assert report.identical, report.describe()


async def record_with_memory(directory: Path) -> list[Event]:
    """A session of a tenant that has a note: it saves one and searches them."""
    asking = SessionConfig(features=Features(memory=True), seed=1)
    async with recording(directory, asking, memory=True) as recorder:
        store = recorder.runtime.store
        session = await store.get_session(recorder.session_id)
        assert session is not None
        note = "The tests are run with make check."
        await store.add_note(session.tenant_id, note, written_by="user", limit=9)
        await recorder.run('!tool remember {"text": "The user likes tabs."}')
        await recorder.run('!tool recall {"query": "make check"}')
        return await recorder.log()


def used_memory(events: list[Event]) -> None:
    (shown,) = (e.data for e in events if isinstance(e.data, MemoryShown))
    assert [note.text for note in shown.notes] == ["The tests are run with make check."]
    results = [e.data for e in events if isinstance(e.data, ToolCompleted)]
    assert all(result.ok for result in results)
    assert [ref.kind for result in results for ref in result.refs] == ["note", "note"]
    assert not [e for e in events if isinstance(e.data, WorkspaceSnapshotted)]


async def test_a_session_with_memory_replays_identically_with_no_notes_kept(
    tmp_path: Path,
) -> None:
    events = await record_with_memory(tmp_path)
    used_memory(events)

    for length in range(1, len(events) + 1):
        report = await replay(events[:length])
        assert report.identical, f"{length} events: {report.describe()}"


async def test_a_session_recorded_with_memory_replays_identically() -> None:
    events = [Event.model_validate_json(line) for line in NOTED.read_text().splitlines()]
    used_memory(events)

    report = await replay(events)

    assert report.identical, report.describe()


async def test_every_prefix_of_a_log_replays_identically(tmp_path: Path) -> None:
    """An export taken while a run is in progress, or a log cut by a fork, stops anywhere."""
    events = await recorded(tmp_path, WRITE, "!say thanks")

    for length in range(1, len(events) + 1):
        report = await replay(events[:length])
        assert report.identical, f"{length} events: {report.describe()}"


async def test_a_changed_base_prompt_diverges_at_the_first_model_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events = await recorded(tmp_path, WRITE)
    monkeypatch.setattr(prompt, "BASE_PROMPT", "You are a different agent.")

    report = await replay(events)

    first_request = seq_of(events, ModelRequested)
    assert report.divergence == Divergence(
        first_request, "digest", "model.requested", "model.requested", ("system",)
    )
    assert report.describe() == (
        f"diverged at seq {first_request} (model.requested): "
        "the system digest of the request changed"
    )


async def test_a_changed_tool_description_changes_the_tools_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events = await recorded(tmp_path, WRITE)
    spec = files.READ_FILE.spec.model_copy(update={"description": "Show a file."})
    monkeypatch.setattr(files.READ_FILE, "spec", spec)

    report = await replay(events)

    # The JSON protocol also lists the tools in the system prompt.
    assert report.divergence is not None
    assert report.divergence.seq == seq_of(events, ModelRequested)
    assert report.divergence.differing == ("system", "tools")


async def test_an_edited_tool_result_diverges_at_the_request_that_shows_it_to_the_model(
    tmp_path: Path,
) -> None:
    events = await recorded(tmp_path, WRITE, "!say thanks")
    write_result = seq_of(events, ToolCompleted, 2)  # the first is the harness's listing

    report = await replay(edited(events, write_result, output="Wrote something else."))

    shown = seq_of(events, ModelRequested, 2)
    assert report.divergence == Divergence(
        shown, "digest", "model.requested", "model.requested", ("messages",)
    )


async def test_an_edited_decision_is_a_payload_difference_at_that_event(tmp_path: Path) -> None:
    events = await recorded(tmp_path, WRITE)
    decided = seq_of(events, ToolRequested, 2)

    report = await replay(edited(events, decided, decision="deny", rule="readonly"))

    assert report.divergence == Divergence(
        decided, "payload", "tool.requested", "tool.requested", ("decision", "rule")
    )
    assert "differs in decision, rule" in report.describe()


async def test_a_log_the_engine_would_not_write_names_the_event_it_writes_instead(
    tmp_path: Path,
) -> None:
    events = await recorded(tmp_path, "!say hello")
    created = events[0].data
    without_brief = created.config.model_copy(
        update={"features": created.config.features.model_copy(update={"env_brief": False})}
    )

    report = await replay(edited(events, 1, config=without_brief))

    listing = seq_of(events, ToolRequested)
    assert report.divergence == Divergence(
        listing, "event_type", "tool.requested", "model.requested"
    )
    assert report.describe() == (
        f"diverged at seq {listing} (tool.requested): the engine produced model.requested instead"
    )


async def test_an_event_the_engine_never_writes_is_where_it_stopped(tmp_path: Path) -> None:
    events = await recorded(tmp_path, "!say hello")
    extra = events[-1].model_copy(update={"seq": len(events) + 1})

    report = await replay([*events, extra])

    assert report.divergence == Divergence(len(events) + 1, "stopped", "run.completed")


async def test_a_cancelled_tool_call_replays_identically(tmp_path: Path) -> None:
    async with recording(tmp_path) as recorder:
        await recorder.send('!tool run {"command": "sleep 60"}')
        drive = asyncio.create_task(recorder.drive())
        await recorder.reaches(ToolStarted, 2)  # the harness's listing, then the command
        stored = await recorder.runtime.store.append(recorder.session_id, [CancelRequested()])
        await recorder.runtime.bus.publish(recorder.session_id, Appended(seq=stored[-1].seq))
        await drive
        events = await recorder.log()
    (completed,) = [e.data for e in events if isinstance(e.data, RunCompleted)]
    assert completed.status == "cancelled"

    report = await replay(events)

    assert report.identical, report.describe()


async def test_a_call_cut_off_by_a_crash_replays_identically(tmp_path: Path) -> None:
    """The worker dies while a command runs; the next one records that it was interrupted."""
    async with recording(tmp_path) as recorder:
        await recorder.send('!tool run {"command": "touch started; sleep 60"}')
        drive = asyncio.create_task(recorder.drive())
        await until(lambda: asyncio.to_thread((recorder.workspace / "started").exists))
        drive.cancel()
        await asyncio.wait({drive})
        await recorder.drive()
        events = await recorder.log()
    assert events[-1].data.final_text.startswith("Done. The tool returned: The harness restarted")

    report = await replay(events)

    assert report.identical, report.describe()


async def test_a_call_started_again_after_a_crash_replays_identically(tmp_path: Path) -> None:
    """A crash during an idempotent call leaves `tool.started` twice: the second attempt's
    result is the only one, and the replay has to restart its drive to get there."""
    events = await recorded(tmp_path, WRITE)
    started = seq_of(events, ToolStarted, 2)
    again = events[started - 1].model_copy(
        update={"data": events[started - 1].data.model_copy(update={"attempt": 2})}
    )
    crashed = [*events[:started], again, *events[started:]]
    crashed = [event.model_copy(update={"seq": seq}) for seq, event in enumerate(crashed, 1)]

    report = await replay(crashed)

    assert report.identical, report.describe()


@pytest.mark.parametrize("reason", ["too_large", "failed"])
async def test_a_snapshot_that_could_not_be_taken_replays_identically(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    async def no_snapshot(session_id: str) -> None:
        if reason == "failed":
            raise SandboxError("the disk is full")

    async with recording(tmp_path) as recorder:
        monkeypatch.setattr(recorder.runtime.sandboxes, "snapshot", no_snapshot)
        await recorder.run(WRITE)
        events = await recorder.log()
    (snapshot,) = [e.data for e in events if isinstance(e.data, WorkspaceSnapshotted)]
    assert (snapshot.snapshot_id, snapshot.reason) == (None, reason)

    report = await replay(events)

    assert report.identical, report.describe()


@pytest.mark.parametrize(
    ("endpoints", "kind", "faults", "called", "status"),
    [
        ([scripted()], "connection", 7, ["default"] * 8, "completed"),
        ([scripted(retry_window_s=0)], "connection", 4, ["default"] * 4, "failed"),
        (
            [scripted(retry_window_s=0, fallback="backup"), scripted("backup")],
            "connection",
            5,
            ["default"] * 4 + ["backup", "default", "backup"],
            "completed",
        ),
        ([scripted(retry_window_s=0)], "timeout", 2, ["default"] * 2, "failed"),
        (
            # Half of a run's budget: after one such call there is no time for another.
            [scripted(request_timeout_s=900, fallback="backup"), scripted("backup")],
            "timeout",
            2,
            ["default", "backup"] * 2,
            "completed",
        ),
    ],
    ids=["waited out", "given up", "with a fallback", "hung", "hung, with a fallback"],
)
async def test_an_outage_of_the_model_server_replays_identically(
    tmp_path: Path,
    endpoints: list[EndpointConfig],
    kind: str,
    faults: int,
    called: list[str],
    status: str,
) -> None:
    """A log holds neither the retry window nor the name of the fallback, only what came of
    them. With a fallback there is a second run, which asks its own endpoint once."""
    left = faults

    async def away(request: ModelRequest, *, on_delta: DeltaSink | None = None) -> ModelResult:
        nonlocal left
        if left == 0:
            return await answer(request, on_delta=on_delta)
        left -= 1
        raise ModelError(kind, "The model server is away", retryable=True)

    async def no_wait(seconds: float) -> None:
        return None

    async with recording(tmp_path, endpoints=endpoints) as recorder:
        _, client = recorder.runtime.models.get("default")
        answer, client.complete = client.complete, away
        recorder.runtime.engine._sleep = no_wait
        for text in ("!say hello", "!say again")[: len(endpoints)]:
            await recorder.run(text)
        events = await recorder.log()
    assert [e.data.endpoint for e in events if isinstance(e.data, ModelRequested)] == called
    assert events[-1].data.status == status

    for length in range(1, len(events) + 1):
        report = await replay(events[:length])
        assert report.identical, f"{length} events: {report.describe()}"


def text_file(lines: int) -> str:
    return "".join(f"line {number} " + "x" * 48 + "\n" for number in range(lines))


async def test_compaction_replays_identically_though_a_log_does_not_hold_the_context_window(
    tmp_path: Path,
) -> None:
    async with recording(tmp_path, context_window=9000) as recorder:
        await asyncio.to_thread(recorder.workspace.mkdir, parents=True)
        await asyncio.to_thread((recorder.workspace / "big.txt").write_text, text_file(60))
        for _ in range(10):
            await recorder.run('!tool read_file {"path": "big.txt"}')
        events = await recorder.log()
    strategies = {e.data.strategy for e in events if isinstance(e.data, ContextCompacted)}
    assert strategies == {"elide", "summarize"}

    report = await replay(events)

    assert report.identical, report.describe()


async def test_a_prompt_that_never_fitted_replays_identically(tmp_path: Path) -> None:
    async with recording(tmp_path, context_window=1200) as recorder:
        await recorder.run("!say hello")
        events = await recorder.log()
    assert not any(isinstance(e.data, ModelRequested) for e in events)
    assert events[-1].data.error.kind == "context_overflow"

    report = await replay(events)

    assert report.identical, report.describe()


async def test_a_prompt_that_did_not_fit_after_compaction_replays_identically(
    tmp_path: Path,
) -> None:
    """Five small results, then one that fills the window: eliding every older result, down
    to the newest one, is still not enough."""
    elide_only = SessionConfig(features=Features(compaction="elide"))
    async with recording(tmp_path, elide_only, context_window=4300) as recorder:
        await asyncio.to_thread(recorder.workspace.mkdir, parents=True)
        await asyncio.to_thread((recorder.workspace / "small.txt").write_text, text_file(4))
        await asyncio.to_thread((recorder.workspace / "huge.txt").write_text, text_file(200))
        for _ in range(5):
            await recorder.run('!tool read_file {"path": "small.txt"}')
        await recorder.run('!tool read_file {"path": "huge.txt"}')
        events = await recorder.log()
    compacted = [event.seq for event in events if isinstance(event.data, ContextCompacted)][-1]
    assert isinstance(events[compacted].data, ModelFailed)
    assert events[compacted].data.error.kind == "context_overflow"

    report = await replay(events)

    assert report.identical, report.describe()


async def test_events_that_are_not_a_session_log_are_refused(tmp_path: Path) -> None:
    events = await recorded(tmp_path, "!say hello")

    with pytest.raises(RecordingError, match="holds no events"):
        await replay([])
    with pytest.raises(RecordingError, match="expected seq 2, found 3"):
        await replay([events[0], *events[2:]])
    with pytest.raises(RecordingError, match=r"session\.created opens a log"):
        await replay([events[1].model_copy(update={"seq": 1})])


def exported(directory: Path, events: list[Event]) -> Path:
    file = directory / "session.jsonl"
    file.write_text("".join(event.model_dump_json() + "\n" for event in events))
    return file


def test_the_command_prints_the_report_and_exits_with_0_when_identical(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    events = asyncio.run(recorded(tmp_path, WRITE))

    assert cli.main(["replay", str(exported(tmp_path, events))]) == 0

    assert capsys.readouterr().out == (
        f"identical: the engine reproduced all {len(events)} events\n"
    )


def test_the_command_exits_with_1_when_the_replay_diverges(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    events = asyncio.run(recorded(tmp_path, WRITE))
    monkeypatch.setattr(prompt, "BASE_PROMPT", "You are a different agent.")

    assert cli.main(["replay", str(exported(tmp_path, events))]) == 1

    assert capsys.readouterr().out.startswith("diverged at seq 8 (model.requested): the system")


def test_the_command_exits_with_2_on_a_file_that_is_not_a_log(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    not_events = tmp_path / "bad.jsonl"
    not_events.write_text(json.dumps({"seq": 1}) + "\n")
    events = asyncio.run(recorded(tmp_path, "!say hello"))
    gap = exported(tmp_path, [events[0], *events[2:]])

    assert cli.main(["replay", str(not_events)]) == 2
    assert "line 1 is not an event" in capsys.readouterr().err
    assert cli.main(["replay", str(gap)]) == 2
    assert "expected seq 2, found 3" in capsys.readouterr().err
    assert cli.main(["replay", str(tmp_path / "missing.jsonl")]) == 2
    assert "cannot be read" in capsys.readouterr().err
