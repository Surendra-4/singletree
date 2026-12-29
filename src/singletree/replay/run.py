"""The replay itself: the engine, its stand-ins, and the loop that feeds it the recorded input."""

from __future__ import annotations

from collections.abc import Sequence

from singletree.bus.memory import MemoryBus
from singletree.config import MemoryConfig, WebConfig
from singletree.engine import Engine
from singletree.events import Event
from singletree.protocols import EngineDeps
from singletree.replay.log import Diverged, Finished, ReplayLog, Restart
from singletree.replay.report import Divergence, ReplayReport
from singletree.replay.standins import (
    NoSandbox,
    RecordedModel,
    RecordedNotes,
    RecordedSource,
    RecordedSteps,
    RecordedTools,
)
from singletree.store.memory import MemoryStore
from singletree.testing import ImmediateScheduler
from singletree.tools import builtin_registry
from singletree.tools.base import BuiltinRegistry
from singletree.tools.memory import add_memory_tools
from singletree.tools.web import add_web_tools
from singletree.web.fetch import WebClient

_WORKER = "replay"


async def replay(events: Sequence[Event]) -> ReplayReport:
    """Drive the engine over the recorded log and report whether it wrote the same log again.

    What people added (messages, approvals, cancels) is fed in at the position it was recorded
    at. Everything else has to come out of the engine. Raises RecordingError when `events` is
    not a session log.
    """
    log = await ReplayLog.open(events)
    engine = Engine(
        EngineDeps(
            store=log,
            bus=MemoryBus(),
            models=RecordedModel(log),
            scheduler=ImmediateScheduler(),
            sandboxes=NoSandbox(log),
            tools=RecordedTools(log, _every_tool()),
            steps=RecordedSteps(log),
            new_id=log.new_id,
            now=log.now,
            monotonic=lambda: 0.0,
            notes=RecordedNotes(log),
            source=RecordedSource(log),
        ),
        sleep=_no_sleep,
    )
    try:
        await _drive_to_the_end(engine, log)
    except Finished:
        pass
    except Diverged as found:
        return ReplayReport(len(log.recorded), found.divergence)
    return ReplayReport(len(log.recorded))


def _every_tool() -> BuiltinRegistry:
    """Every tool a server can have, for their specs: a replay runs none of them."""
    tools = builtin_registry()
    add_web_tools(tools, WebClient(WebConfig(fetch=True, search_url="http://search.invalid")))
    add_memory_tools(tools, MemoryStore(), MemoryConfig())
    return tools


async def _drive_to_the_end(engine: Engine, log: ReplayLog) -> None:
    """Drive, feed the next recorded input, and drive again, until the recording is used up.

    A drive that restarts twice at one position will never get past it; like a drive that
    ends with recorded events still to come and no input to feed, that is a divergence."""
    restarted_at = 0
    while not log.finished:
        try:
            await engine.drive(log.session_id, worker_id=_WORKER)
        except Restart:
            if log.head > restarted_at:
                restarted_at = log.head
                continue
        else:
            if await log.feed():
                continue
        if not log.finished:
            raise Diverged(Divergence(log.head + 1, "stopped", log.recorded[log.head].data.type))


async def _no_sleep(_seconds: float) -> None:
    """Backoff between failed model calls protects a server; a replay has none."""
