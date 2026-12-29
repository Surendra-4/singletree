"""What the engine is given in place of a model server, tools and a sandbox during a replay.

Each stand-in answers from the recording: the step the model took, the result the tool gave,
the outcome of the completion check. None of them computes anything, so whatever differs in
the replayed log comes from the engine and the step runner's `prepare`, which are the real ones.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping, Sequence
from itertools import chain

from pydantic import JsonValue

from singletree.actions import DefaultStepRunner
from singletree.actions.runner import tools_digest
from singletree.config import EndpointConfig
from singletree.engine import context
from singletree.events import (
    CheckCompleted,
    ContextCompacted,
    Event,
    EventData,
    MemoryShown,
    ModelCompleted,
    ModelFailed,
    ModelRequested,
    RunCompleted,
    SessionConfig,
    ShownNote,
    ToolCompleted,
    ToolsOffered,
    ToolStarted,
    WorkspaceSnapshotted,
)
from singletree.protocols import (
    Capabilities,
    DeltaSink,
    DirEntry,
    ExecResult,
    ExistenceCheck,
    FileChange,
    ModelClient,
    ModelError,
    ModelRequest,
    ModelResult,
    PreparedStep,
    RefTable,
    Sandbox,
    SandboxError,
    SandboxUnavailable,
    Step,
    Tool,
    ToolContext,
    ToolOutput,
    ToolRegistry,
    ToolSpec,
)
from singletree.replay.log import Diverged, ReplayLog, Restart
from singletree.replay.report import Divergence
from singletree.state import offered_specs

_OVERFLOW = "context_overflow"
_ROOM_IN_MESSAGE = re.compile(r"room for (-?\d+)")  # how the engine words an overflow
_UNLIMITED = 1 << 40  # tokens no transcript reaches, and seconds no outage lasts


class RecordedModel:
    """The model registry and its one client.

    A log does not say how large the model's context window was, and the engine compacts by
    it. So before each model call the window is set to the largest one under which the engine
    compacts exactly where the recording did.

    Nor does it say how long the endpoint's faults were put up with, what its fallback was, or
    how long a call to it could take. The first two are read off what the run did next. The
    last only decides how soon a run turns to a fallback, so here it is always soon enough.
    """

    def __init__(self, log: ReplayLog) -> None:
        self._log = log

    def get(self, name: str) -> tuple[EndpointConfig, ModelClient]:
        return self._endpoint(name), self

    def names(self) -> list[str]:
        return [self._log.config.model]

    async def capabilities(self) -> Capabilities:
        """Raises the fault of a recorded call that failed before it could be requested."""
        coming = self._until_request()
        failed = coming[-1] if coming and isinstance(coming[-1], ModelFailed) else None
        compacts = any(isinstance(data, ContextCompacted) for data in coming)
        if failed is not None and not (failed.error.kind == _OVERFLOW and compacts):
            # Nothing but the fault is left of this call, so the fault is all there is to
            # reproduce. An overflow that followed a compaction has to come out of the
            # engine's own arithmetic, below.
            error = failed.error
            raise ModelError(error.kind, error.message, retryable=error.retryable)
        request = self._nearest_request()
        enforced = request is not None and request.enforced
        endpoint = self._endpoint(self._log.config.model)
        reserved = -context.token_budget(Capabilities(context_window=0), endpoint)
        return Capabilities(context_window=_prompt_budget(coming) + reserved, json_schema=enforced)

    async def check(self) -> None:
        return None

    async def complete(
        self, request: ModelRequest, *, on_delta: DeltaSink | None = None
    ) -> ModelResult:
        """The engine asks the client itself only for summaries; steps go through
        `RecordedSteps`. No text means the recorded summary could not be had either."""
        summary = next(
            (
                data.summary
                for data in self._until_request()
                if isinstance(data, ContextCompacted) and data.strategy == "summarize"
            ),
            None,
        )
        return ModelResult(text=summary or "")

    async def close(self) -> None:
        return None

    def _endpoint(self, name: str) -> EndpointConfig:
        request = self._nearest_request()
        following = self._called_next(name)
        return EndpointConfig(
            name=name,
            base_url="replay:",
            model=request.model if request is not None else name,
            request_timeout_s=_UNLIMITED,
            retry_window_s=_UNLIMITED if following == name else 0,
            fallback=following if following != name else None,
        )

    def _called_next(self, name: str) -> str | None:
        """The endpoint of the run's next recorded model call, None when it makes no other.
        `name` is where its calls go now, and a call that failed before it was requested says
        its endpoint only where that is another."""
        for position in range(self._log.head, len(self._log.recorded)):
            data = self._log.recorded[position].data
            if isinstance(data, RunCompleted):
                break
            if isinstance(data, ModelRequested | ModelFailed):
                return data.endpoint or name
        return None

    def _until_request(self) -> list[EventData]:
        """The recorded events from here up to the next model request, or up to the failure
        recorded in its place."""
        coming: list[EventData] = []
        for event in self._log.ahead():
            coming.append(event.data)
            if isinstance(event.data, ModelRequested | ModelFailed):
                break
        return coming

    def _nearest_request(self) -> ModelRequested | None:
        """The next recorded model request, else the last one: they went to the same server."""
        head, recorded = self._log.head, self._log.recorded
        for position in chain(range(head, len(recorded)), range(head - 1, -1, -1)):
            data = recorded[position].data
            if isinstance(data, ModelRequested):
                return data
        return None


def _prompt_budget(coming: Sequence[EventData]) -> int:
    """The most prompt tokens the model can have had room for, given what the engine did
    before its next request: it compacts above one share of the budget, summarises when
    eliding leaves more than another, and fails the call when the prompt still does not fit."""
    below = math.inf
    last_estimate = 0
    for data in coming:
        if isinstance(data, ContextCompacted):
            if below == math.inf:
                below = data.tokens_before / context.COMPACT_ABOVE
            if data.strategy == "summarize":
                below = min(below, data.tokens_before / context.COMPACT_TARGET)
            last_estimate = data.tokens_after
        elif isinstance(data, ModelFailed) and data.error.kind == _OVERFLOW:
            stated = _ROOM_IN_MESSAGE.search(data.error.message)
            if stated is not None:
                return int(stated[1])
            below = min(below, last_estimate)
    return _UNLIMITED if below == math.inf else math.ceil(below) - 1


class RecordedSteps(DefaultStepRunner):
    """Prepares every request for real, so its digests are those of the code under test, and
    hands back the recorded step in place of calling a model."""

    def __init__(self, log: ReplayLog) -> None:
        self._log = log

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
        # The engine records the request and then executes it, so the request is the last
        # event of the replayed log.
        requested = self._log.recorded[self._log.head - 1].data
        assert isinstance(requested, ModelRequested)
        for event in self._log.ahead():
            data = event.data
            if isinstance(data, ModelCompleted) and data.call_id == requested.call_id:
                return Step(
                    text=data.text,
                    reasoning=data.reasoning,
                    calls=data.calls,
                    finish_reason=data.finish_reason,
                    usage=data.usage,
                    ttft_ms=data.timing.ttft_ms,
                    total_ms=data.timing.total_ms,
                    raw=data.raw,
                    parse_error=data.parse_error,
                )
            if isinstance(data, ModelFailed) and data.call_id == requested.call_id:
                error = data.error
                raise ModelError(error.kind, error.message, retryable=error.retryable)
        raise await self._log.cut_short()


class RecordedTools:
    """The real tools' specs, which are part of every request, with the recorded results."""

    def __init__(self, log: ReplayLog, tools: ToolRegistry) -> None:
        self._log = log
        self._tools = tools

    def get(self, name: str) -> Tool | None:
        tool = self._tools.get(name)
        return None if tool is None else _RecordedTool(tool.spec, self._log)

    def writes_workspace(self, name: str) -> bool:
        return self._tools.writes_workspace(name)

    def specs(self, config: SessionConfig) -> list[ToolSpec]:
        """The session's tools as the recording had them. Which web tools a server has on is in
        its configuration and not in the log, so the digest of a recorded request tells."""
        offered = self._tools.specs(config)
        if not config.features.web:
            return offered
        choices = [
            [spec for spec in offered if spec.name != left_out]
            for left_out in (None, "web_search", "web_fetch")
        ]
        head, recorded = self._log.head, self._log.recorded
        for position in chain(range(head, len(recorded)), range(head - 1, -1, -1)):
            data = recorded[position].data
            if isinstance(data, ModelRequested):
                beside = _offered_before(recorded, position)
                for choice in choices:
                    # A request that was asked for the final answer offered no tool at all.
                    if choice and tools_digest([*choice, *beside]) == data.tools_digest:
                        return choice
        return offered


class _RecordedTool:
    def __init__(self, spec: ToolSpec, log: ReplayLog) -> None:
        self.spec = spec
        self._log = log

    async def run(self, args: Mapping[str, JsonValue], ctx: ToolContext) -> ToolOutput:
        for event in self._log.ahead():
            data = event.data
            if isinstance(data, ToolStarted) and data.call_id == ctx.call_id:
                raise Restart  # the call was started again: this attempt died with its worker
            if isinstance(data, ToolCompleted) and data.call_id == ctx.call_id:
                return ToolOutput(
                    ok=data.ok,
                    output=data.output,
                    error=data.error,
                    refs=data.refs,
                    truncated=data.truncated,
                    full_output_path=data.full_output_path,
                )
        raise await self._log.cut_short()


class RecordedSource:
    """What the recording says was offered from outside the registry, and what those tools
    answered."""

    def __init__(self, log: ReplayLog) -> None:
        self._log = log

    async def offer(self, config: SessionConfig, last: ToolsOffered | None) -> ToolsOffered | None:
        due = self._log.due()
        return due if isinstance(due, ToolsOffered) else last

    def tool(self, spec: ToolSpec) -> Tool:
        return _RecordedTool(spec, self._log)

    async def end_session(self, session_id: str) -> None:
        return None


def _offered_before(recorded: Sequence[Event], position: int) -> list[ToolSpec]:
    """The specs that a request at this position offered beside the registry's."""
    for earlier in range(position - 1, -1, -1):
        data = recorded[earlier].data
        if isinstance(data, ToolsOffered):
            return offered_specs(data)
    return []


class RecordedNotes:
    """The notes the recording shows at this point, or none: a replay has no store of notes."""

    def __init__(self, log: ReplayLog) -> None:
        self._log = log

    async def __call__(self, tenant_id: str) -> Sequence[ShownNote]:
        due = self._log.due()
        return due.notes if isinstance(due, MemoryShown) else ()


class NoSandbox:
    """The sandbox provider and its one sandbox. The engine uses them itself for two things:
    completion checks and snapshots. Both are answered from the recording; there are no files."""

    def __init__(self, log: ReplayLog) -> None:
        self._log = log

    async def selftest(self) -> None:
        return None

    async def get(self, session_id: str, tenant_id: str) -> Sandbox:
        return self

    async def snapshot(self, session_id: str) -> str | None:
        """The recorded outcome. Where the recording has none, the result the tool stand-in
        just gave was written by the engine itself (the call was cancelled, or cut off by a
        crash), and the drive that wrote it never got to a snapshot."""
        due = self._log.due()
        if not isinstance(due, WorkspaceSnapshotted):
            raise Restart
        if due.reason == "failed":
            raise SandboxError("the recorded snapshot failed")
        return due.snapshot_id

    async def diff(self, session_id: str, older: str | None, newer: str) -> list[FileChange]:
        """As many changes as the recorded snapshot counted: the count is all a log keeps."""
        changed = next(
            (
                event.data.files_changed
                for event in self._log.ahead()
                if isinstance(event.data, WorkspaceSnapshotted) and event.data.snapshot_id == newer
            ),
            0,
        )
        return [FileChange(path=str(number), change="modified") for number in range(changed)]

    async def read_snapshot_file(
        self, session_id: str, snapshot_id: str, path: str, *, max_bytes: int | None = None
    ) -> bytes:
        raise _no_workspace()

    async def clone(
        self, source_session_id: str, snapshot_id: str | None, session_id: str, tenant_id: str
    ) -> None:
        raise _no_workspace()

    async def destroy(self, session_id: str) -> None:
        return None

    async def running(self) -> int:
        return 0

    async def close(self) -> None:
        return None

    async def exec(
        self,
        command: str,
        *,
        timeout_s: float,
        cwd: str = ".",
        stdin: bytes | None = None,
        max_output_chars: int = 65_536,
    ) -> ExecResult:
        """The recorded outcome of the completion check the engine is running."""
        due = self._log.due()
        if isinstance(due, CheckCompleted):
            return ExecResult(exit_code=due.exit_code, stdout=due.output, stderr="")
        if due is not None and not await self._log.feed():
            raise Diverged(
                Divergence(self._log.head + 1, "event_type", due.type, "check.completed")
            )
        raise await self._log.cut_short()

    async def read_file(self, path: str, *, max_bytes: int = 1_000_000) -> bytes:
        raise _no_workspace()

    async def write_file(self, path: str, data: bytes) -> None:
        raise _no_workspace()

    async def stat(self, path: str) -> DirEntry | None:
        raise _no_workspace()

    async def walk(self, path: str = ".", *, max_entries: int = 2000) -> list[DirEntry]:
        raise _no_workspace()


def _no_workspace() -> SandboxUnavailable:
    return SandboxUnavailable("A replay has no workspace.")
