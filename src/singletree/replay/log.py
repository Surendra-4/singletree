"""The log a replay writes: the engine's store, checked against the recording as it grows.

The replayed log and the recording stay equal event for event, so a position in one is a
position in the other, and everything the stand-ins need to know ("what did this tool call
return?") is a look ahead in the recording from where the replayed log ends.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from singletree.events import (
    ApprovalResolved,
    CancelRequested,
    Event,
    EventData,
    ModelFailed,
    ModelRequested,
    RunStarted,
    SessionConfig,
    SessionCreated,
    ToolRequested,
    ToolsOffered,
    UserMessage,
)
from singletree.protocols import SeqConflict, SingletreeError
from singletree.replay.report import Divergence, difference
from singletree.store.memory import MemoryStore

# What people add to a log. The engine produces everything else, and is checked on it.
INPUT = (UserMessage, ApprovalResolved, CancelRequested)


class RecordingError(SingletreeError):
    """The events handed to a replay are not a session log."""


# The three signals below pass through the engine, which turns any `Exception` raised by a
# tool or a model call into a recorded failure. They must not be caught that way.


class Restart(BaseException):
    """The recorded drive ended while this work ran (a crash, or input that stopped it), so
    the work has no result. The engine has to fold the log and decide again, as it did then."""


class Finished(BaseException):
    """Every recorded event has been reproduced."""


class Diverged(BaseException):
    def __init__(self, divergence: Divergence) -> None:
        super().__init__(divergence.describe())
        self.divergence = divergence


class ReplayLog(MemoryStore):
    def __init__(self, recorded: Sequence[Event]) -> None:
        super().__init__(now=self.now)
        self.recorded = _checked(recorded)
        self.head = 0  # events in the replayed log; `recorded[head]` is the next to reproduce
        self.offered = ToolsOffered()  # as the replayed log last recorded it
        self.session_id = ""
        self._fresh_ids = 0

    @classmethod
    async def open(cls, recorded: Sequence[Event]) -> ReplayLog:
        """A log holding the recording's `session.created`. Raises RecordingError."""
        log = cls(recorded)
        created = log.recorded[0].data
        assert isinstance(created, SessionCreated)
        tenant = await log.create_tenant("replay")
        session = await log.create_session(
            tenant.id,
            created.config,
            parent_id=created.parent_id,
            forked_at_seq=created.forked_at_seq,
        )
        log.session_id = session.id
        log.head = 1
        return log

    @property
    def config(self) -> SessionConfig:
        created = self.recorded[0].data
        assert isinstance(created, SessionCreated)
        return created.config

    @property
    def finished(self) -> bool:
        return self.head >= len(self.recorded)

    def ahead(self) -> Sequence[Event]:
        """The recorded events that are not reproduced yet."""
        return self.recorded[self.head :]

    def due(self) -> EventData | None:
        """The next recorded event that the engine itself has to produce."""
        return next((e.data for e in self.ahead() if not isinstance(e.data, INPUT)), None)

    def now(self) -> datetime:
        """The time of the next recorded event: the engine decided on it at about that time,
        and the replayed log stores it under that time. So the run's time budget and the time
        spent waiting for approvals come out as they did."""
        return self.recorded[min(self.head, len(self.recorded) - 1)].ts

    def new_id(self, prefix: str) -> str:
        """The id the recording gave the run, model call or harness call that the engine is
        about to record, so both logs name things alike. A new id when no such event is ahead."""
        for event in self.ahead():
            data = event.data
            if prefix == "run" and isinstance(data, RunStarted):
                return data.run_id
            if prefix == "model" and isinstance(data, ModelRequested | ModelFailed):
                return data.call_id
            if prefix == "call" and isinstance(data, ToolRequested) and data.origin == "harness":
                return data.call.call_id
        self._fresh_ids += 1
        return f"{prefix}_replay{self._fresh_ids}"

    async def append(
        self,
        session_id: str,
        events: Sequence[EventData],
        *,
        expected_seq: int | None = None,
        writer: str | None = None,
        wake: bool = False,
        dedupe_key: str | None = None,
    ) -> list[Event]:
        """Store what the engine appends, each event checked against the recorded one at its
        position. Recorded input that is due at a position goes in first and the append fails
        with SeqConflict, which is what the engine saw when that input arrived.

        Raises Diverged at the first event that differs, and Finished when the engine appends
        past the end of the recording."""
        stored: list[Event] = []
        for data in events:
            if self.finished:
                raise Finished
            behind = expected_seq is not None and expected_seq + len(stored) != self.head
            if await self.feed() or behind:
                raise SeqConflict(self.head)
            divergence = difference(self.head + 1, self.recorded[self.head].data, data)
            if divergence is not None:
                raise Diverged(divergence)
            stored.append(await self._keep(data))
        return stored

    async def feed(self) -> bool:
        """Append the recorded input that comes next. False when the next event is not input."""
        fed = False
        while not self.finished and isinstance(self.recorded[self.head].data, INPUT):
            await self._keep(self.recorded[self.head].data)
            fed = True
        return fed

    async def cut_short(self) -> BaseException:
        """What work raises when the recording holds no result for it."""
        await self.feed()
        return Finished() if self.finished else Restart()

    async def _keep(self, data: EventData) -> Event:
        (event,) = await super().append(self.session_id, [data])
        self.head += 1
        if isinstance(data, ToolsOffered):
            self.offered = data
        return event


def _checked(events: Sequence[Event]) -> tuple[Event, ...]:
    recorded = tuple(events)
    if not recorded:
        raise RecordingError("the log holds no events")
    for position, event in enumerate(recorded, start=1):
        if event.seq != position:
            raise RecordingError(f"expected seq {position}, found {event.seq}")
        if isinstance(event.data, SessionCreated) != (position == 1):
            raise RecordingError("session.created opens a log, and only opens it")
    return recorded
