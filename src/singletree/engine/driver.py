"""The driver: performs the effect `decide` asks for, records it in the log, and repeats.

It holds nothing the log does not hold. Every append names the log head it was decided
against, so input that arrives in between is noticed, folded in and decided on again.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from enum import Enum
from typing import Literal

from singletree.config import EndpointConfig
from singletree.engine import context, permissions
from singletree.engine.busy import WaitsOutBusy
from singletree.engine.decide import (
    BRIEF_TOOL,
    Append,
    Brief,
    CallModel,
    Idle,
    ProbeFiles,
    Return,
    RunCheck,
    RunTool,
    StartRun,
    Wait,
    decide,
    notes_due,
)
from singletree.events import (
    Appended,
    BusItem,
    CacheOutcome,
    Check,
    CheckCompleted,
    ContextCompacted,
    Delta,
    ErrorInfo,
    EventData,
    FilesProbed,
    MemoryShown,
    MessageDelivered,
    ModelCompleted,
    ModelFailed,
    ModelRequested,
    Ref,
    RunCompleted,
    RunStarted,
    Timing,
    ToolCall,
    ToolCompleted,
    ToolRequested,
    ToolsOffered,
    ToolStarted,
    Usage,
    WorkspaceSnapshotted,
)
from singletree.filenames import probe
from singletree.offloop import off_loop
from singletree.protocols import (
    HARNESS_DIR,
    Capabilities,
    DeltaKind,
    DeltaSink,
    DriveOutcome,
    DriveResult,
    EngineDeps,
    FileChange,
    LeaseLost,
    ModelClient,
    ModelError,
    ModelRequest,
    ModelResult,
    NotFound,
    PreparedStep,
    QueueFull,
    QueueNotice,
    SandboxError,
    SandboxUnavailable,
    SeqConflict,
    SessionRecord,
    SlotLease,
    Step,
    ToolContext,
    ToolOutput,
    ToolSpec,
)
from singletree.state import (
    Entry,
    SessionState,
    advance,
    conversation,
    elided,
    offered_specs,
    summarized,
)

logger = logging.getLogger(__name__)

Sleep = Callable[[float], Awaitable[None]]
StatusText = Literal["queued", "retrying", "started", "done"]
_PAGE = 500  # events read from the store at a time
_MAX_SNAPSHOT_REFS = 50  # files of one call that join the references


class _Watch(Enum):
    ABORTED = "aborted"  # external input made the awaited work pointless; it was cancelled


@dataclass(slots=True)
class _Spent:
    """What a model call has used so far. A model server tells the numbers with the end of its
    answer, so for a call that never gets there they are worked out from what was sent and what
    came back."""

    prompt_tokens: int
    sent: bool = False  # the server was asked
    chars: int = 0  # of the answer, as far as it was streamed

    def usage(self, chars_per_token: float) -> Usage:
        return Usage(
            prompt_tokens=self.prompt_tokens,
            completion_tokens=math.ceil(self.chars / chars_per_token),
        )


class _Counting:
    """A model client for one call, which notes in `spent` what passes through it. It stands
    below the step runner, which shows only a part of an answer: not the arguments of a tool
    call that is written as JSON."""

    def __init__(self, client: ModelClient, spent: _Spent) -> None:
        self._client = client
        self._spent = spent

    async def capabilities(self) -> Capabilities:
        return await self._client.capabilities()

    async def check(self) -> None:
        await self._client.check()

    async def complete(
        self, request: ModelRequest, *, on_delta: DeltaSink | None = None
    ) -> ModelResult:
        async def count(kind: DeltaKind, piece: str) -> None:
            self._spent.chars += len(piece)
            if on_delta is not None:
                await on_delta(kind, piece)

        self._spent.sent = True
        return await self._client.complete(request, on_delta=count)

    async def close(self) -> None:
        await self._client.close()


class Engine:
    """Drives sessions from their logs. It keeps no session state between calls, so one
    instance serves every session a worker holds, and any worker can pick up any session."""

    def __init__(
        self,
        deps: EngineDeps,
        *,
        sleep: Sleep = asyncio.sleep,
        tool_grace_s: float = 30.0,
        poll_s: float = 2.0,
    ) -> None:
        """`tool_grace_s` is how long past its own timeout a tool may run before the engine
        cancels it. Tools time their commands out themselves and report that cleanly; this
        deadline only catches a tool that hangs.

        `poll_s` is how long a drive that waits on a model call, a tool or a check goes
        without word from the bus before it reads the log itself. The bus may lose items;
        a cancel or an interrupt must still arrive."""
        self._deps = deps
        self._sleep = sleep
        self._tool_grace_s = tool_grace_s
        self._poll_s = poll_s

    async def drive(self, session_id: str, *, worker_id: str) -> DriveResult:
        session = await self._deps.store.get_session(session_id)
        if session is None:
            raise NotFound(f"session {session_id}")
        drive = _Drive(
            self._deps, self._sleep, self._tool_grace_s, self._poll_s, session, worker_id
        )
        try:
            return await drive.run()
        except asyncio.CancelledError:
            await self._clear_up_if_deleted(session_id)
            raise
        except Exception as error:
            # A deletion shows in many ways: an append finds no session, a snapshot no directory.
            if await self._clear_up_if_deleted(session_id):
                raise NotFound(f"session {session_id}") from error
            raise

    async def _clear_up_if_deleted(self, session_id: str) -> bool:
        """Whether the session was deleted during its drive, which has ended now. Then what the
        drive has made for it since, a workspace or a container, is removed (see `deletion`)."""
        try:
            if await self._deps.store.get_session(session_id) is not None:
                return False
            await self._deps.source.end_session(session_id)
            await self._deps.sandboxes.destroy(session_id)
        except Exception:
            # The caller has an error of its own to report, and a store that is down is mostly
            # the cause of that one too.
            logger.warning(
                "could not look after a session whose drive broke off",
                extra={"session_id": session_id},
                exc_info=True,
            )
            return False
        return True


class _Drive:
    """One call to `Engine.drive`: the folded state and the bus subscription it works from."""

    def __init__(
        self,
        deps: EngineDeps,
        sleep: Sleep,
        tool_grace_s: float,
        poll_s: float,
        session: SessionRecord,
        worker_id: str,
    ) -> None:
        self._deps = deps
        self._sleep = sleep
        self._tool_grace_s = tool_grace_s
        self._poll_s = poll_s
        self._session_id = session.id
        self._tenant_id = session.tenant_id
        self._worker_id = worker_id
        self._state = SessionState()
        self._tools: list[ToolSpec] = []
        self._specs: dict[str, ToolSpec] = {}
        self._builtin: list[ToolSpec] = []  # the built-in tools this session is given
        self._writers: frozenset[str] = frozenset()  # tools that can change the workspace
        self._input = asyncio.Event()  # the bus announced events beyond our head
        self._stale = False  # external events were folded in since the last decision
        # The last model call that was cut off, by id, and what it had used by then.
        self._cut_off: tuple[str, Usage] | None = None

    async def run(self) -> DriveResult:
        outcome: DriveOutcome
        # Subscribe before loading, so nothing appended after the load goes unannounced.
        async with self._deps.bus.subscribe(self._session_id) as items:
            listener = asyncio.create_task(self._listen(items))
            try:
                await self._reload()
                self._builtin = self._deps.tools.specs(self._state.config)
                self._take_tools()
                outcome = await self._loop()
            except LeaseLost:
                logger.info("lease lost", extra=self._log_fields())
                outcome = "lost_lease"
            finally:
                await _stop(listener)
        return DriveResult(outcome=outcome, seen_seq=self._state.seq)

    async def _loop(self) -> Literal["idle", "waiting"]:
        while True:
            self._stale = False
            endpoint = self._endpoint()
            effect = decide(
                self._state,
                now=self._deps.now(),
                specs=self._specs,
                endpoint=endpoint,
                writers=self._writers,
            )
            if isinstance(effect, Brief | CallModel) and await self._show_notes():
                continue  # they are in the log now: decide again
            match effect:
                case Idle():
                    return "idle"
                case Wait():
                    return "waiting"
                case Append(events):
                    await self._try_append(self._with_usage(events))
                case StartRun(message_ids):
                    started = RunStarted(run_id=self._deps.new_id("run"))
                    delivered = [MessageDelivered(message_id=i) for i in message_ids]
                    await self._try_append([started, *delivered])
                case Brief():
                    listing = ToolCall(
                        call_id=self._deps.new_id("call"),
                        name=BRIEF_TOOL,
                        args={"path": ".", "depth": 2},
                    )
                    await self._try_append(
                        [
                            ToolRequested(
                                call=listing,
                                origin="harness",
                                rule="harness",
                                delegation=self._delegation(),
                            )
                        ]
                    )
                case RunTool(call, attempt):
                    await self._run_tool(call, attempt)
                case Return(call, answer):
                    await self._return(call, answer)
                case RunCheck(check):
                    await self._run_check(check)
                case ProbeFiles(names):
                    await self._probe(names)
                case CallModel(backoff_s, fallback):
                    own = self._state.config.model if endpoint is None else endpoint.name
                    await self._call_model(fallback or own, backoff_s)

    async def _show_notes(self) -> bool:
        """Record the notes of earlier sessions when they are due and there are any. From then
        on the model is shown what the log holds, and a replay needs no store of notes."""
        source = self._deps.notes
        if source is None or not notes_due(self._state):
            return False
        notes = await source(self._tenant_id)
        if not notes:
            return False
        await self._try_append([MemoryShown(notes=tuple(notes))])
        return True

    def _with_usage(self, events: Sequence[EventData]) -> Sequence[EventData]:
        """`decide` closes a call that was cut off, and cannot know what the call had used. The
        drive that made the call does."""
        if self._cut_off is None:
            return events
        call_id, usage = self._cut_off
        return [
            event.model_copy(update={"usage": usage})
            if isinstance(event, ModelFailed) and event.call_id == call_id
            else event
            for event in events
        ]

    # ---- the log

    def _delegation(self) -> str | None:
        """What the events of the work at hand carry: the id of the open delegation, if the
        work is its sub-agent's."""
        run = self._state.run
        return None if run is None or run.sub is None else run.sub.call_id

    async def _require_session(self) -> None:
        """Raise NotFound when the session is gone: then its sandbox is gone with it, and that
        is no fault to report."""
        if await self._deps.store.get_session(self._session_id) is None:
            raise NotFound(f"session {self._session_id}")

    async def _reload(self) -> None:
        """Fold in what the log holds beyond this drive's head. A drive starts with the whole
        log to read, so it is read and folded a page at a time: a long log in one piece would
        keep every other session of this process waiting."""
        state = self._state
        while True:
            page = await self._deps.store.read(self._session_id, after_seq=state.seq, limit=_PAGE)
            if page:
                state = advance(state, page)
            if len(page) < _PAGE:
                break
        if state is not self._state:
            self._advance_to(state)
            self._stale = True

    async def _try_append(self, events: Sequence[EventData]) -> bool:
        """Append against the head this drive decided from. False means external input got
        there first: it has been folded in and the caller's decision may no longer hold."""
        try:
            stored = await self._deps.store.append(
                self._session_id, events, expected_seq=self._state.seq, writer=self._worker_id
            )
        except SeqConflict:
            await self._reload()
            return False
        delegation = self._delegation()
        self._advance_to(advance(self._state, stored))
        for event in events:
            if isinstance(event, RunCompleted):
                verified = "none" if event.verified is None else str(event.verified).lower()
                self._deps.metrics.runs.labels(event.status, verified).inc()
            elif isinstance(event, ToolCompleted) and event.call_id == delegation:
                self._deps.metrics.delegations.labels(delegation_outcome(event)).inc()
        await self._deps.bus.publish(self._session_id, Appended(seq=stored[-1].seq))
        return True

    def _advance_to(self, state: SessionState) -> None:
        offered = self._state.offered
        self._state = state
        if state.offered is not offered:
            self._take_tools()

    def _take_tools(self) -> None:
        """The session's tools: the built-in ones, then those its log records as offered."""
        recorded = offered_specs(self._state.offered)
        self._tools = [*self._builtin, *recorded]
        self._specs = {spec.name: spec for spec in self._tools}
        offered = {spec.name for spec in recorded}
        self._writers = frozenset(
            name for name in self._specs if self._deps.tools.writes_workspace(name, offered)
        )

    async def _record(self, *events: EventData) -> None:
        """Append the result of work already done. Input that moved the head does not undo the
        work, so fold it in and append again until it is in the log."""
        while not await self._try_append(events):
            pass

    async def _listen(self, items: AsyncIterator[BusItem]) -> None:
        """Flag input the bus announces. A subscription that ends (the bus drops a reader that
        falls behind) or fails does not end the drive: `_watch` goes on reading the log."""
        failure: Exception | None = None
        try:
            async for item in items:
                if isinstance(item, Appended) and item.seq > self._state.seq:
                    self._input.set()
        except Exception as exc:
            failure = exc
        logger.warning(
            "bus subscription ended; reading the log every %g s instead",
            self._poll_s,
            extra=self._log_fields(),
            exc_info=failure,
        )

    async def _watch[T](
        self, work: Awaitable[T], abort: Callable[[SessionState], bool]
    ) -> T | Literal[_Watch.ABORTED]:
        """Await `work` while following external input. When `abort` holds for the state with
        that input folded in, cancel the work and say so instead of returning its result.

        Input is looked for when the bus announces it, and every `poll_s` seconds anyway."""
        task = asyncio.ensure_future(work)
        try:
            while not abort(self._state):
                signal = asyncio.ensure_future(self._input.wait())
                try:
                    await asyncio.wait(
                        {task, signal}, timeout=self._poll_s, return_when=asyncio.FIRST_COMPLETED
                    )
                finally:
                    signal.cancel()
                if task.done():
                    return task.result()
                self._input.clear()
                await self._reload()
            return _Watch.ABORTED
        finally:
            if not task.done():
                await _stop(task)

    # ---- tools and checks

    async def _run_tool(self, call: ToolCall, attempt: int) -> None:
        delegation = self._delegation()
        started_event = ToolStarted(call_id=call.call_id, attempt=attempt, delegation=delegation)
        if not await self._try_append([started_event]):
            return
        started = self._deps.monotonic()
        result = await self._watch(self._invoke(call), _cancelled)
        if result is _Watch.ABORTED:
            return
        seconds = self._deps.monotonic() - started
        await self._record_result(call, result, seconds, delegation)
        if call.name in self._writers and self._state.config.features.snapshots:
            await self._snapshot(call.call_id, delegation)

    async def _return(self, call: ToolCall, answer: str) -> None:
        """End a delegation with its sub-agent's answer. The call was started when the
        sub-agent was, so what is left is its result, which the tool cuts to the budget."""
        sub = self._state.run.sub if self._state.run else None
        assert sub is not None  # `decide` returns an answer only while the delegation is open
        result = await self._watch(self._invoke(call, answer), _cancelled)
        if result is _Watch.ABORTED:
            return
        seconds = (self._deps.now() - sub.started_at).total_seconds()
        await self._record_result(call, result, seconds, None)

    async def _record_result(
        self, call: ToolCall, result: ToolOutput, seconds: float, delegation: str | None
    ) -> None:
        self._deps.metrics.tool_call_seconds.labels(call.name).observe(seconds)
        if result.error is not None:
            self._deps.metrics.tool_failures.labels(call.name, result.error.kind).inc()
        await self._record(
            ToolCompleted(
                call_id=call.call_id,
                ok=result.ok,
                output=result.output,
                error=result.error,
                refs=result.refs,
                duration_ms=seconds * 1000,
                truncated=result.truncated,
                full_output_path=result.full_output_path,
                delegation=delegation,
            )
        )

    async def _invoke(self, call: ToolCall, answer: str = "") -> ToolOutput:
        """Run one tool call. Whatever goes wrong comes back as a failed result the model can
        read: a tool that hangs or raises must not take the run down with it.

        A sandbox operation that finds every sandbox in use is tried again for about a minute
        before the call fails for it (see `busy`). The log holds nothing of the wait: the
        model is not told, a replay has no wait to repeat, and a worker that takes over from
        one that died while waiting applies the crash rule to the `tool.started` it finds."""
        tool = self._deps.tools.get(call.name)
        if tool is None:  # not one of the registry's: made from the spec the log records
            tool = self._deps.source.tool(self._specs[call.name])
        budgets = self._state.config.budgets
        limit = budgets.tool_timeout_s
        try:
            sandbox = await self._deps.sandboxes.get(self._session_id, self._tenant_id)
            async with asyncio.timeout(limit + self._tool_grace_s) as deadline:
                patient = WaitsOutBusy(
                    sandbox, self._sleep, on_wait=lambda wait_s: _put_off(deadline, wait_s)
                )
                tool_context = ToolContext(
                    call_id=call.call_id,
                    sandbox=patient,
                    budgets=budgets,
                    session_id=self._session_id,
                    tenant_id=self._tenant_id,
                    answer=answer,
                    features=self._state.config.features,
                )
                return await tool.run(call.args, tool_context)
        except TimeoutError:
            return _tool_failure("timeout", f"{call.name} did not finish within {limit:g} s.")
        except SandboxUnavailable:
            await self._require_session()
            logger.exception("sandbox unavailable", extra=self._log_fields())
            return _tool_failure(
                "sandbox_unavailable",
                "The sandbox is not available. This is a fault of the server, not of your "
                "call: stop and report it.",
            )
        except Exception as exc:
            await self._require_session()
            logger.exception("tool crashed", extra={**self._log_fields(), "tool": call.name})
            return _tool_failure("tool_crashed", f"{call.name} crashed: {_text(exc)}")

    async def _snapshot(self, call_id: str, delegation: str | None) -> None:
        """Record the workspace after a call that may have changed it. When that cannot be
        done the run goes on, because the tool did run, and the log says so: a fork from this
        point must not hand out an older snapshot's files as if they were current."""
        snapshot_id: str | None = None
        files_changed = 0
        refs: tuple[Ref, ...] = ()
        reason = ""
        try:
            snapshot_id = await self._deps.sandboxes.snapshot(self._session_id)
            if snapshot_id is None:
                reason = "too_large"
            else:
                changed = await self._changed_since_last(snapshot_id)
                files_changed = len(changed)
                refs = self._unnamed(changed)
        except (SandboxError, SandboxUnavailable):
            logger.warning("snapshot failed", extra=self._log_fields(), exc_info=True)
            snapshot_id, reason = None, "failed"
        await self._record(
            WorkspaceSnapshotted(
                snapshot_id=snapshot_id,
                call_id=call_id,
                files_changed=files_changed,
                reason=reason,
                refs=refs,
                delegation=delegation,
            )
        )

    def _unnamed(self, changed: Sequence[FileChange]) -> tuple[Ref, ...]:
        """The files a call left behind that the references do not hold: what a shell command
        wrote, which no tool result names. Where reference arguments are limited to the known
        files, the model could not name such a file at all: in one run of the bench it asked
        three times to read the file its own command had just made, and was given another.
        The count is bounded, so that a command that unpacks an archive does not flood the
        table."""
        known = set(self._state.refs.get("file", ()))
        paths = [
            change.path
            for change in changed
            if change.change != "deleted"
            and change.path not in known
            and change.path.split("/")[0] != HARNESS_DIR
        ]
        return tuple(Ref(kind="file", value=path) for path in paths[:_MAX_SNAPSHOT_REFS])

    async def _changed_since_last(self, snapshot_id: str) -> Sequence[FileChange]:
        """What differs from the snapshot before this one. An imported log names snapshots of
        the workspace it was exported from, which this one never had: then every file counts,
        as it does for a first snapshot."""
        sandboxes = self._deps.sandboxes
        try:
            return await sandboxes.diff(self._session_id, self._state.last_snapshot_id, snapshot_id)
        except NotFound:
            return await sandboxes.diff(self._session_id, None, snapshot_id)

    async def _run_check(self, check: Check) -> None:
        result = await self._watch(self._check(check), _cancelled)
        if result is not _Watch.ABORTED:
            await self._record(result)

    async def _check(self, check: Check) -> CheckCompleted:
        try:
            sandbox = await self._deps.sandboxes.get(self._session_id, self._tenant_id)
            # A check that could not run counts as failed, and the model would be sent back to
            # mend work that nothing is wrong with: so a check waits for a sandbox as well.
            result = await WaitsOutBusy(sandbox, self._sleep).exec(
                check.command,
                timeout_s=check.timeout_s,
                max_output_chars=self._state.config.budgets.max_tool_output_chars,
            )
        except (SandboxError, SandboxUnavailable) as exc:
            if isinstance(exc, SandboxUnavailable):
                await self._require_session()
                logger.error(
                    "sandbox unavailable: a completion check could not run",
                    extra={**self._log_fields(), "check": check.name},
                    exc_info=exc,
                )
            return CheckCompleted(name=check.name, ok=False, output=str(exc))
        parts = [result.stdout.strip(), result.stderr.strip()]
        if result.timed_out:
            parts.append(f"(timed out after {check.timeout_s:g} s)")
        return CheckCompleted(
            name=check.name,
            ok=result.exit_code == 0 and not result.timed_out,
            exit_code=result.exit_code,
            output="\n".join(part for part in parts if part),
            duration_ms=result.duration_ms,
        )

    async def _probe(self, names: tuple[str, ...]) -> None:
        probed = await self._watch(self._probed(names), _cancelled)
        if probed is not _Watch.ABORTED:
            await self._record(probed)

    async def _probed(self, names: tuple[str, ...]) -> FilesProbed:
        """Where the sandbox cannot be reached, nothing is reported missing: the answer is
        accepted as it was before there was a look."""
        try:
            sandbox = await self._deps.sandboxes.get(self._session_id, self._tenant_id)
            return await probe(WaitsOutBusy(sandbox, self._sleep), names)
        except (SandboxError, SandboxUnavailable) as exc:
            if isinstance(exc, SandboxUnavailable):
                await self._require_session()
                logger.error(
                    "sandbox unavailable: the files the request names could not be looked for",
                    extra=self._log_fields(),
                    exc_info=exc,
                )
            return FilesProbed(names=names)

    # ---- the model

    def _endpoint(self) -> EndpointConfig | None:
        """Where the next model call goes unless `decide` turns to a fallback: where the run's
        last one went, or the session's own endpoint when that one is not configured any more."""
        own = self._state.config.model
        run = conversation(self._state).run
        for name in (own if run is None else run.endpoint, own):
            with contextlib.suppress(NotFound):
                return self._deps.models.get(name)[0]
        return None

    async def _call_model(self, name: str, backoff_s: float) -> None:
        call_id = self._deps.new_id("model")
        if backoff_s > 0 and not await self._hold_back(call_id, backoff_s):
            return
        if not await self._offer_tools():
            return
        try:
            endpoint, client = self._deps.models.get(name)
        except NotFound:
            await self._model_unavailable(
                call_id,
                name,
                ErrorInfo(kind="unknown_model", message=f"No model endpoint is named {name}."),
            )
            return
        try:
            capabilities = await client.capabilities()
        except ModelError as exc:
            await self._model_unavailable(call_id, name, self._fault(exc))
            return
        prepared = await self._fit(call_id, endpoint, client, capabilities)
        run = conversation(self._state).run
        if prepared is None or run is None or self._stale:
            return
        delegation = self._delegation()
        requested = ModelRequested(
            delegation=delegation,
            call_id=call_id,
            run_id=run.run_id,
            step=run.steps + 1,
            endpoint=endpoint.name,
            model=endpoint.model,
            protocol=prepared.protocol,
            enforced=prepared.enforced,
            system_digest=prepared.system_digest,
            tools_digest=prepared.tools_digest,
            messages_digest=prepared.messages_digest,
            est_prompt_tokens=prepared.est_prompt_tokens,
            grounded_params=prepared.grounded_params,
        )
        if not await self._try_append([requested]):
            return
        spent = _Spent(prepared.est_prompt_tokens)
        try:
            outcome = await self._watch(
                self._generate(prepared, endpoint, _Counting(client, spent), call_id),
                _cancelled_or_interrupted,
            )
        finally:
            await self._say(call_id, "done")
        if outcome is _Watch.ABORTED:
            # The call stays open in the log; `decide` closes it for the right reason.
            if spent.sent:
                self._cut_off = (call_id, spent.usage(self._state.chars_per_token))
            return
        if isinstance(outcome, ErrorInfo):
            # A server that never began to answer may not have been there at all.
            usage = spent.usage(self._state.chars_per_token) if spent.chars else None
            failed = ModelFailed(call_id=call_id, error=outcome, usage=usage, delegation=delegation)
            await self._record(failed)
            return
        step, lease = outcome
        completed = _completed(call_id, step, lease, capabilities, delegation)
        while not await self._try_append([completed, *self._requests(step, call_id)]):
            pass

    async def _offer_tools(self) -> bool:
        """Before the first model call of a run, record what the session is offered beyond the
        built-in tools, if that is not what the log last said: the run uses what is recorded.
        A session that was never offered any has no record. False when input came first, and
        the call has to be decided again."""
        run = self._state.run
        # What is offered is the session's: a sub-agent has the tools its parent's run has.
        if run is None or run.sub is not None or run.steps:
            return True
        config = self._state.config
        outside = await self._deps.source.offer(config)
        added = self._deps.tools.added(config)
        offered = outside.model_copy(update={"tools": (*added, *outside.tools)})
        if offered == (self._state.offered or ToolsOffered()):
            return True
        return await self._try_append([offered])

    async def _hold_back(self, call_id: str, seconds: float) -> bool:
        """Wait before calling a model server that failed the last call, and say so on the
        stream. False when the run was cancelled meanwhile: then the call is not made."""
        end: StatusText = "done"
        await self._say(call_id, "retrying")
        try:
            if await self._watch(self._sleep(seconds), _cancelled) is not _Watch.ABORTED:
                end = "started"
        finally:
            await self._say(call_id, end)
        return end == "started"

    async def _say(self, call_id: str, status: StatusText, *, ahead: int | None = None) -> None:
        """Tell whoever follows the stream where a model call stands. See `Delta`."""
        delta = Delta(kind="status", call_id=call_id, text=status, ahead=ahead)
        await self._deps.bus.publish(self._session_id, delta)

    def _requests(self, step: Step, call_id: str) -> list[ToolRequested]:
        delegation = self._delegation()
        return [
            permissions.request(
                proposed,
                call_id,
                mode=self._state.config.permission_mode,
                grants=self._state.grants,
                specs=self._specs,
            ).model_copy(update={"delegation": delegation})
            for proposed in step.calls
        ]

    async def _generate(
        self, prepared: PreparedStep, endpoint: EndpointConfig, client: ModelClient, call_id: str
    ) -> tuple[Step, SlotLease] | ErrorInfo:
        async def publish(kind: DeltaKind, text: str) -> None:
            delta = Delta(kind=kind, call_id=call_id, text=text)
            await self._deps.bus.publish(self._session_id, delta)

        # A call that waits for a slot looks like one that thinks: open, with no output. So a
        # call that has to wait says so, and says when the wait is over. A call that finds a
        # slot free says nothing.
        waited = False

        async def queued(ahead: int) -> None:
            nonlocal waited
            waited = True
            await self._say(call_id, "queued", ahead=ahead)

        try:
            async with self._lease(endpoint, queued) as lease:
                if waited:
                    await self._say(call_id, "started")
                step = await self._deps.steps.execute(
                    prepared,
                    client,
                    config=self._state.config,
                    tools=self._tools,
                    refs=self._state.refs,
                    slot_id=lease.slot_id,
                    new_call_id=lambda: self._deps.new_id("call"),
                    on_delta=publish,
                    exists=self._exists,
                    final_only=self._final_only(),
                )
        except (ModelError, QueueFull) as exc:
            return self._fault(exc)
        return step, lease

    async def _exists(self, kind: str, value: str) -> bool:
        """Whether the workspace holds this file or directory right now. Grounding asks this
        about a path no tool result has shown; a path the sandbox will not inspect does not
        exist as far as the model is concerned."""
        if kind not in ("file", "dir"):
            return False
        try:
            sandbox = await self._deps.sandboxes.get(self._session_id, self._tenant_id)
            entry = await sandbox.stat(value)
        except (SandboxError, SandboxUnavailable):
            return False
        return entry is not None and entry.is_dir == (kind == "dir")

    async def _model_unavailable(self, call_id: str, endpoint: str, error: ErrorInfo) -> None:
        """Record a model call that could not even be requested. `decide` then retries or ends
        the run from the log, as it does for any other fault."""
        fallback = endpoint if endpoint != self._state.config.model else None
        delegation = self._delegation()
        failed = ModelFailed(call_id=call_id, error=error, endpoint=fallback, delegation=delegation)
        await self._record(failed)

    def _fault(self, exc: ModelError | QueueFull) -> ErrorInfo:
        """A fault of the model server or its queue, as the log records it. Anything else
        that a model call raises is a bug in the harness and is left to propagate."""
        if isinstance(exc, QueueFull):
            return ErrorInfo(kind="queue_full", message=str(exc), retryable=True)
        return ErrorInfo(kind=exc.kind, message=str(exc), retryable=exc.retryable)

    def _lease(
        self, endpoint: EndpointConfig, on_queued: QueueNotice | None = None
    ) -> AbstractAsyncContextManager[SlotLease]:
        return self._deps.scheduler.lease(
            endpoint=endpoint.name,
            session_id=self._session_id,
            tenant_id=self._tenant_id,
            on_queued=on_queued,
        )

    # ---- the context budget

    async def _prepare(
        self, endpoint: EndpointConfig, capabilities: Capabilities, entries: Sequence[Entry]
    ) -> PreparedStep:
        """Render the request for these entries. The work grows with the transcript, so a
        long one is rendered off the event loop, like the fold of a long log."""
        state, tools, final_only = self._state, self._tools, self._final_only()
        delegated = self._delegation() is not None
        return await off_loop(
            len(entries),
            lambda: self._deps.steps.prepare(
                endpoint=endpoint,
                capabilities=capabilities,
                config=state.config,
                transcript=[entry.item for entry in entries],
                tools=tools,
                refs=state.refs,
                chars_per_token=state.chars_per_token,
                final_only=final_only,
                delegated=delegated,
            ),
        )

    def _final_only(self) -> bool:
        """Whether the next model step may use no tool, because the stall guard has asked for
        the final answer. It is read from the folded log, so a call retried after a fault or
        resumed by another worker is prepared and read the same way."""
        run = conversation(self._state).run
        return run is not None and run.forced_answer == "due"

    async def _fit(
        self,
        call_id: str,
        endpoint: EndpointConfig,
        client: ModelClient,
        capabilities: Capabilities,
    ) -> PreparedStep | None:
        """Prepare the next request, compacting the transcript first when it has grown past
        the budget. None means no request can be made now and the driver must decide again."""
        budget = context.token_budget(capabilities, endpoint)
        mode = self._state.config.features.compaction
        prepared = await self._prepare(endpoint, capabilities, conversation(self._state).entries)
        if mode != "off" and prepared.est_prompt_tokens > context.COMPACT_ABOVE * budget:
            prepared = await self._elide(endpoint, capabilities, prepared)
            if (
                mode == "elide_then_summarize"
                and prepared.est_prompt_tokens > context.COMPACT_TARGET * budget
            ):
                summarised = await self._summarize(endpoint, client, capabilities, prepared, budget)
                if summarised is None:
                    return None
                prepared = summarised
            # Four recent outputs of full size are more than a small window holds. Losing the
            # older of them costs a tool call to see again; not fitting costs the run.
            keep = context.KEEP_RECENT
            while prepared.est_prompt_tokens > budget and keep > 1:
                keep -= 1
                prepared = await self._elide(endpoint, capabilities, prepared, keep)
        if prepared.est_prompt_tokens > budget:
            await self._model_unavailable(
                call_id,
                endpoint.name,
                ErrorInfo(
                    kind="context_overflow",
                    message=(
                        f"The prompt needs about {prepared.est_prompt_tokens} tokens and the "
                        f"model has room for {budget}."
                    ),
                ),
            )
            return None
        return prepared

    async def _elide(
        self,
        endpoint: EndpointConfig,
        capabilities: Capabilities,
        before: PreparedStep,
        keep: int = context.KEEP_RECENT,
    ) -> PreparedStep:
        talk = conversation(self._state)
        call_ids = context.elidable(talk.transcript, keep)
        if not call_ids:
            return before
        after = await self._prepare(endpoint, capabilities, elided(talk.entries, call_ids))
        await self._record(
            ContextCompacted(
                strategy="elide",
                elided_call_ids=call_ids,
                tokens_before=before.est_prompt_tokens,
                tokens_after=after.est_prompt_tokens,
                delegation=self._delegation(),
            )
        )
        return after

    async def _summarize(
        self,
        endpoint: EndpointConfig,
        client: ModelClient,
        capabilities: Capabilities,
        before: PreparedStep,
        budget: int,
    ) -> PreparedStep | None:
        """Replace the oldest steps with a summary. Returns `before` when there is nothing to
        summarise or no summary could be had, and None when the run was cancelled meanwhile."""
        upto_seq = context.summary_cut(conversation(self._state).entries)
        if upto_seq is None:
            return before
        summary = await self._watch(self._summary(endpoint, client, upto_seq, budget), _cancelled)
        if summary is _Watch.ABORTED:
            return None
        if not summary:
            return before
        entries = conversation(self._state).entries
        after = await self._prepare(endpoint, capabilities, summarized(entries, upto_seq, summary))
        await self._record(
            ContextCompacted(
                strategy="summarize",
                summary=summary,
                summarized_upto_seq=upto_seq,
                tokens_before=before.est_prompt_tokens,
                tokens_after=after.est_prompt_tokens,
                delegation=self._delegation(),
            )
        )
        return after

    async def _summary(
        self, endpoint: EndpointConfig, client: ModelClient, upto_seq: int, budget: int
    ) -> str:
        """Ask the model for the summary. Empty when it could not be had: compaction is an
        optimisation, and the caller still checks whether the prompt fits without it."""
        try:
            async with self._lease(endpoint) as lease:
                request = context.summary_request(
                    conversation(self._state).entries,
                    upto_seq,
                    model=endpoint.model,
                    config=self._state.config,
                    slot_id=lease.slot_id,
                    max_tokens=min(context.SUMMARY_MAX_TOKENS, endpoint.max_output_tokens),
                    max_chars=int(budget * self._state.chars_per_token),
                )
                result = await client.complete(request)
        except Exception:
            logger.warning("summarisation failed", extra=self._log_fields(), exc_info=True)
            return ""
        return result.text.strip()

    def _log_fields(self) -> dict[str, str]:
        return {"session_id": self._session_id, "worker_id": self._worker_id}


async def _stop[T](task: asyncio.Future[T]) -> None:
    """Cancel background work and wait until it has let go. Waiting this way, and not by
    awaiting the task, keeps a cancellation aimed at the caller from being swallowed."""
    task.cancel()
    await asyncio.wait({task})
    if not task.cancelled() and (error := task.exception()) is not None:
        logger.warning("background work failed", exc_info=error)


def _put_off(deadline: asyncio.Timeout, seconds: float) -> None:
    """Move a deadline that is running by this much."""
    when = deadline.when()
    assert when is not None  # it was made with a delay
    deadline.reschedule(when + seconds)


def _cancelled(state: SessionState) -> bool:
    return state.cancel_requested


def _cancelled_or_interrupted(state: SessionState) -> bool:
    return state.cancel_requested or any(m.delivery == "interrupt" for m in state.queued)


def delegation_outcome(result: ToolCompleted) -> str:
    """How a delegation ended, as the metric counts it: one of `metrics.DELEGATION_OUTCOMES`."""
    if result.ok:
        return "completed"
    kind = result.error.kind if result.error else ""
    if kind in ("step_cap", "stalled", "interrupted", "cancelled"):
        return kind
    return "budget_exhausted" if kind in ("max_steps", "max_tokens", "max_seconds") else "failed"


def _completed(
    call_id: str,
    step: Step,
    lease: SlotLease,
    capabilities: Capabilities,
    delegation: str | None,
) -> ModelCompleted:
    cache: CacheOutcome = "n/a"
    if step.usage.cached_tokens > 0:
        cache = "hit"
    elif capabilities.slots is not None:
        cache = "miss"
    return ModelCompleted(
        call_id=call_id,
        text=step.text,
        reasoning=step.reasoning,
        calls=step.calls,
        finish_reason=step.finish_reason,
        usage=step.usage,
        timing=Timing(queue_ms=lease.queue_ms, ttft_ms=step.ttft_ms, total_ms=step.total_ms),
        slot=lease.slot_id,
        cache=cache,
        raw=step.raw,
        parse_error=step.parse_error,
        delegation=delegation,
    )


def _tool_failure(kind: str, message: str) -> ToolOutput:
    return ToolOutput(ok=False, output="", error=ErrorInfo(kind=kind, message=message))


def _text(exc: Exception) -> str:
    return f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
