"""What a replay found: the recording was reproduced, or the first place where it was not."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from singletree.events import EventData, ModelRequested

# Facts about the machine and the moment a session ran on, not about what the harness decided.
# Ids are not listed: the replay gives its runs and calls the ids the recording gave them.
_NOT_COMPARED: dict[str, frozenset[str]] = {
    "model.completed": frozenset({"timing", "slot", "cache"}),
    "model.failed": frozenset({"usage"}),
    "tool.completed": frozenset({"duration_ms"}),
    "check.completed": frozenset({"duration_ms"}),
    "run.completed": frozenset({"duration_ms"}),
}


@dataclass(frozen=True, slots=True)
class Divergence:
    """The first event the engine did not reproduce."""

    seq: int
    kind: Literal["digest", "event_type", "payload", "stopped"]
    recorded: str  # the type of the recorded event at `seq`
    replayed: str | None = None  # the type the engine produced; None when it produced nothing
    differing: tuple[str, ...] = ()  # the digests ("system", "tools", "messages") or the fields

    def describe(self) -> str:
        where = f"seq {self.seq} ({self.recorded})"
        match self.kind:
            case "digest":
                names = " and ".join(self.differing)
                plural = "s" if len(self.differing) > 1 else ""
                return f"{where}: the {names} digest{plural} of the request changed"
            case "event_type":
                return f"{where}: the engine produced {self.replayed} instead"
            case "payload":
                return f"{where}: the event differs in {', '.join(self.differing)}"
            case "stopped":
                return f"{where}: the engine had nothing more to do"


@dataclass(frozen=True, slots=True)
class ReplayReport:
    events: int  # how many events the recording holds
    divergence: Divergence | None = None

    @property
    def identical(self) -> bool:
        return self.divergence is None

    def describe(self) -> str:
        if self.divergence is None:
            return f"identical: the engine reproduced all {self.events} events"
        return f"diverged at {self.divergence.describe()}"


def difference(seq: int, recorded: EventData, replayed: EventData) -> Divergence | None:
    """How the event the engine produced for position `seq` differs from the recorded one.

    Events are compared as parsed values, so the key order of JSON objects, which PostgreSQL
    does not keep, makes no difference.
    """
    if recorded.type != replayed.type:
        return Divergence(seq, "event_type", recorded.type, replayed.type)
    if isinstance(recorded, ModelRequested) and isinstance(replayed, ModelRequested):
        before, after = _digests(recorded), _digests(replayed)
        changed = tuple(name for name in before if before[name] != after[name])
        if changed:
            return Divergence(seq, "digest", recorded.type, replayed.type, changed)
    skipped = _NOT_COMPARED.get(recorded.type, frozenset())
    old, new = recorded.model_dump(), replayed.model_dump()
    # A field can be left out of a dump while it is unset, so the names come from the type.
    names = [name for name in type(recorded).model_fields if name not in skipped]
    fields = tuple(name for name in names if old.get(name) != new.get(name))
    return Divergence(seq, "payload", recorded.type, replayed.type, fields) if fields else None


def _digests(request: ModelRequested) -> dict[str, str]:
    return {
        "system": request.system_digest,
        "tools": request.tools_digest,
        "messages": request.messages_digest,
    }
