"""What the engine tests share: a fake sandbox and fake tools around the real MemoryStore and
MemoryBus, a clock and ids the test controls, and builders for steps and hand-written logs."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta

from pydantic import JsonValue

from singletree.bus.memory import MemoryBus
from singletree.config import EndpointConfig
from singletree.engine import Engine
from singletree.events import (
    Appended,
    Check,
    Delivery,
    ErrorInfo,
    Event,
    EventData,
    Features,
    MessageDelivered,
    ModelCompleted,
    ModelRequested,
    ProposedCall,
    Ref,
    RunStarted,
    SessionConfig,
    SessionCreated,
    ToolCall,
    ToolRequested,
    Usage,
    UserMessage,
)
from singletree.mcpclient import McpManager
from singletree.metrics import Metrics
from singletree.protocols import (
    Capabilities,
    DirEntry,
    DriveResult,
    EngineDeps,
    ExecResult,
    FileChange,
    InferenceScheduler,
    ModelClient,
    NoteSource,
    Step,
    Tool,
    ToolContext,
    ToolOutput,
    ToolSpec,
    TranscriptItem,
)
from singletree.state import SessionState, apply, canonical, fold
from singletree.store.memory import MemoryStore
from singletree.testing import ImmediateScheduler, NullModelClient, ScriptedStepRunner, StaticModels
from singletree.tools.base import BuiltinRegistry

T0 = datetime(2026, 1, 1, tzinfo=UTC)
PASS = ExecResult(exit_code=0, stdout="", stderr="")

Handler = Callable[[Mapping[str, JsonValue], ToolContext], Awaitable[ToolOutput]]
ScriptedStep = Step | Callable[[Sequence[TranscriptItem]], Step]


class Clock:
    def __init__(self) -> None:
        self.elapsed = 0.0

    def now(self) -> datetime:
        return T0 + timedelta(seconds=self.elapsed)

    def monotonic(self) -> float:
        return self.elapsed


class Ids:
    """`run_1`, `call_2`, ...: one counter, so ids also tell the order they were made in."""

    def __init__(self, start: int = 0) -> None:
        self._last = start

    def __call__(self, prefix: str) -> str:
        self._last += 1
        return f"{prefix}_{self._last}"


class FakeSandbox:
    """Runs nothing. `results` gives, per command, what each run of it returns in turn; the
    last result repeats, and a command with no results passes. `files` is what it holds."""

    def __init__(
        self,
        results: Mapping[str, Sequence[ExecResult]] | None = None,
        *,
        files: Sequence[str] = (),
    ) -> None:
        self._results = {command: list(runs) for command, runs in (results or {}).items()}
        self.commands: list[str] = []
        self.files = list(files)
        self.stats: list[str] = []  # the paths asked about, in order

    async def stat(self, path: str) -> DirEntry | None:
        self.stats.append(path)
        return DirEntry(path=path, is_dir=False) if path in self.files else None

    async def walk(self, path: str = ".", *, max_entries: int = 2000) -> list[DirEntry]:
        return [DirEntry(path=file, is_dir=False) for file in self.files]

    async def exec(
        self,
        command: str,
        *,
        timeout_s: float,
        cwd: str = ".",
        stdin: bytes | None = None,
        max_output_chars: int = 65_536,
    ) -> ExecResult:
        self.commands.append(command)
        runs = self._results.get(command)
        if not runs:
            return PASS
        return runs.pop(0) if len(runs) > 1 else runs[0]


class FakeSandboxes:
    def __init__(self, sandbox: FakeSandbox | None = None) -> None:
        self.sandbox = sandbox or FakeSandbox()
        self.snapshots: list[str] = []

    async def get(self, session_id: str, tenant_id: str) -> FakeSandbox:
        return self.sandbox

    async def snapshot(self, session_id: str) -> str:
        self.snapshots.append(f"snap_{len(self.snapshots) + 1}")
        return self.snapshots[-1]

    async def diff(self, session_id: str, older: str | None, newer: str) -> list[FileChange]:
        return [FileChange(path="changed.txt", change="modified")]


class FakeTool:
    """A tool that answers with its own name and arguments unless given a handler."""

    def __init__(
        self,
        name: str,
        handler: Handler | None = None,
        *,
        mutating: bool = False,
        idempotent: bool = True,
    ) -> None:
        self.spec = ToolSpec(
            name=name,
            description=name,
            parameters={"type": "object"},
            mutating=mutating,
            idempotent=idempotent,
        )
        self._handler = handler
        self.ran: list[str] = []

    async def run(self, args: Mapping[str, JsonValue], ctx: ToolContext) -> ToolOutput:
        self.ran.append(ctx.call_id)
        if self._handler is None:
            return ToolOutput(ok=True, output=f"{self.spec.name} {canonical(args)}")
        return await self._handler(args, ctx)


class FakeTools(BuiltinRegistry):
    """The real registry over fake tools: built-in ones, and `added` ones that every session
    asks for. `ran` lists the ids of the calls that reached any of them, in order."""

    def __init__(
        self, *tools: FakeTool, real: Sequence[Tool] = (), added: Sequence[FakeTool] = ()
    ) -> None:
        super().__init__([*tools, *real])
        self.add(added, lambda config: True)
        self.ran: list[str] = []
        for tool in (*tools, *added):
            tool.ran = self.ran


async def _list_files(args: Mapping[str, JsonValue], ctx: ToolContext) -> ToolOutput:
    files = (Ref(kind="file", value="a.py"), Ref(kind="file", value="b.py"))
    return ToolOutput(ok=True, output="a.py\nb.py", refs=files)


def standard_tools(*, real: Sequence[Tool] = (), **handlers: Handler) -> FakeTools:
    """The four tools the tests use, with the given handlers in place of the default answers."""
    return FakeTools(
        FakeTool("list_files", handlers.get("list_files", _list_files)),
        FakeTool("read_file", handlers.get("read_file")),
        FakeTool("write_file", handlers.get("write_file"), mutating=True),
        FakeTool("run", handlers.get("run"), mutating=True, idempotent=False),
        real=real,
    )


SPECS = {spec.name: spec for spec in standard_tools().specs(SessionConfig())}


def quiet(features: Features | None = None, **fields: object) -> SessionConfig:
    """A session config without the environment brief, which most tests do not want in the log."""
    return SessionConfig(features=features or Features(env_brief=False), **fields)


def models(
    *,
    context_window: int = 8192,
    max_output_tokens: int = 1024,
    slots: int | None = None,
    client: ModelClient | None = None,
    retry_window_s: float = 60,
) -> StaticModels:
    endpoint = EndpointConfig(
        name="default",
        base_url="http://unused",
        model="test",
        max_output_tokens=max_output_tokens,
        retry_window_s=retry_window_s,
    )
    capabilities = Capabilities(context_window=context_window, slots=slots)
    return StaticModels({"default": (endpoint, client or NullModelClient(capabilities))})


def call(call_id: str, name: str, **args: JsonValue) -> ProposedCall:
    return ProposedCall(call=ToolCall(call_id=call_id, name=name, args=args))


def bad_call(call_id: str, name: str = "read_file") -> ProposedCall:
    problem = ErrorInfo(kind="invalid_arguments", message="path: expected a string")
    return ProposedCall(call=ToolCall(call_id=call_id, name=name, args={}), invalid=problem)


def step(*calls: ProposedCall, text: str = "", usage: Usage | None = None) -> Step:
    return Step(
        text=text,
        calls=calls,
        finish_reason="tool_calls" if calls else "stop",
        usage=usage or Usage(),
    )


class Kit:
    """One session on a MemoryStore and the engine that drives it. The model is a script, and
    the tools, sandbox, scheduler, clock, ids and backoff sleeps are fakes the test can read."""

    def __init__(
        self,
        steps: Sequence[ScriptedStep] | ScriptedStepRunner = (),
        *,
        tools: FakeTools | None = None,
        sandbox: FakeSandbox | None = None,
        models: StaticModels | None = None,
        scheduler: InferenceScheduler | None = None,
        ids: Ids | None = None,
        bus: MemoryBus | None = None,
        poll_s: float = 2.0,
        sleep: Callable[[float], Awaitable[None]] | None = None,
        notes: NoteSource | None = None,
    ) -> None:
        self.clock = Clock()
        self.store = MemoryStore(now=self.clock.now, monotonic=self.clock.monotonic)
        self.bus = bus or MemoryBus()
        self.steps = steps if isinstance(steps, ScriptedStepRunner) else ScriptedStepRunner(steps)
        self.tools = tools or standard_tools()
        self.sandboxes = FakeSandboxes(sandbox)
        self.sleeps: list[float] = []
        self.session_id = ""
        self._worker_id = ""
        self.metrics = Metrics()
        self._messages = 0
        deps = EngineDeps(
            store=self.store,
            bus=self.bus,
            models=models or StaticModels(),
            scheduler=scheduler or ImmediateScheduler(),
            sandboxes=self.sandboxes,
            tools=self.tools,
            steps=self.steps,
            new_id=ids or Ids(),
            now=self.clock.now,
            monotonic=self.clock.monotonic,
            source=McpManager(()),
            metrics=self.metrics,
            notes=notes,
        )
        self.engine = Engine(deps, sleep=sleep or self._sleep, tool_grace_s=0.0, poll_s=poll_s)

    async def _sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        await self.pass_time(seconds)

    async def pass_time(self, seconds: float) -> None:
        """Move the clock during a drive. A worker renews the lease while its drive waits."""
        await self.store.heartbeat(self.session_id, self._worker_id, lease_s=seconds + 30)
        self.clock.elapsed += seconds

    async def open(self, config: SessionConfig | None = None) -> Kit:
        tenant = await self.store.create_tenant("t")
        session = await self.store.create_session(tenant.id, config or quiet())
        self.session_id = session.id
        return self

    async def send(self, data: EventData, *, announce: bool = True) -> None:
        """Append external input as the API does: wake the session and tell the bus."""
        stored = await self.store.append(self.session_id, [data], wake=True)
        if announce:
            await self.bus.publish(self.session_id, Appended(seq=stored[-1].seq))

    async def say(
        self,
        text: str,
        *,
        delivery: Delivery = "after_turn",
        checks: Sequence[Check] = (),
        announce: bool = True,
    ) -> None:
        self._messages += 1
        message = UserMessage(
            message_id=f"m{self._messages}", text=text, delivery=delivery, checks=tuple(checks)
        )
        await self.send(message, announce=announce)

    async def drive(self, worker_id: str = "w1") -> DriveResult:
        """What a worker does with a session: claim it, drive it, give the lease back."""
        self._worker_id = worker_id
        await self.store.claim(worker_id, lease_s=30)
        result = await self.engine.drive(self.session_id, worker_id=worker_id)
        if result.outcome != "lost_lease":
            await self.store.release(
                self.session_id,
                worker_id,
                seen_seq=result.seen_seq,
                waiting=result.outcome == "waiting",
            )
        return result

    async def events(self) -> list[Event]:
        return await self.store.read(self.session_id)

    async def types(self) -> list[str]:
        return [event.data.type for event in await self.events()]

    async def of[T](self, kind: type[T]) -> list[T]:
        return [event.data for event in await self.events() if isinstance(event.data, kind)]

    async def state(self) -> SessionState:
        return fold(await self.events())


def log(*datas: EventData) -> list[Event]:
    """A hand-written log: these events in order, from seq 1."""
    return [
        Event(session_id="ses_test", seq=seq, ts=T0, data=data)
        for seq, data in enumerate(datas, start=1)
    ]


def running(*datas: EventData, config: SessionConfig | None = None) -> SessionState:
    """The state of a session whose first run is open, after these further events."""
    return fold(
        log(
            SessionCreated(config=config or quiet()),
            UserMessage(message_id="m1", text="go"),
            RunStarted(run_id="run_1"),
            MessageDelivered(message_id="m1"),
            *datas,
        )
    )


def model_requested(call_id: str, *, est_prompt_tokens: int = 0) -> ModelRequested:
    return ModelRequested(
        call_id=call_id,
        run_id="run_1",
        step=1,
        endpoint="default",
        model="test",
        protocol="native",
        enforced=False,
        system_digest="",
        tools_digest="",
        messages_digest="",
        est_prompt_tokens=est_prompt_tokens,
    )


def model_step(
    call_id: str,
    *calls: ProposedCall,
    text: str = "",
    decision: str = "allow",
    usage: Usage | None = None,
) -> list[EventData]:
    """The events one finished model step leaves in the log, every call with this decision."""
    return [
        model_requested(call_id),
        ModelCompleted(call_id=call_id, text=text, calls=calls, usage=usage or Usage()),
        *[
            ToolRequested(
                call=proposed.call,
                model_call_id=call_id,
                invalid=proposed.invalid,
                decision="deny" if proposed.invalid else decision,
                rule="test",
            )
            for proposed in calls
        ],
    ]


def then(state: SessionState, *datas: EventData, after_s: float = 0) -> SessionState:
    """The state after these further events, stored `after_s` seconds into the session."""
    ts = T0 + timedelta(seconds=after_s)
    for data in datas:
        event = Event(session_id="ses_test", seq=state.seq + 1, ts=ts, data=data)
        state = apply(state, event)
    return state
