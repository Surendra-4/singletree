"""Request and response bodies of the HTTP API that are not already contract types."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, JsonValue

from singletree.config import Limits
from singletree.events import Check, Delivery, Event, Frozen, SessionConfig
from singletree.protocols import DirEntry, FileChange, SessionRecord

_TITLE_CHARS = 200


class CreateSession(Frozen):
    title: str = Field(default="", max_length=_TITLE_CHARS)
    # Any subset of SessionConfig, nested fields included; the rest comes from the defaults.
    config: dict[str, JsonValue] = Field(default_factory=dict)


class RenameSession(Frozen):
    title: str = Field(max_length=_TITLE_CHARS)


class SessionList(Frozen):
    sessions: tuple[SessionRecord, ...]
    next_before: str | None  # pass as `before` for the next page; null on the last page


class PostMessage(Frozen):
    text: str = Field(min_length=1)
    message_id: str | None = Field(default=None, min_length=1, max_length=128)
    delivery: Delivery = "after_turn"
    checks: tuple[Check, ...] = ()


class MessageAccepted(Frozen):
    message_id: str
    seq: int


class EventPage(Frozen):
    events: tuple[Event, ...]
    head_seq: int


class ResolveApproval(Frozen):
    call_id: str
    decision: Literal["allow", "deny"]
    scope: Literal["once", "session"] = "once"
    note: str = Field(default="", max_length=2000)


class Accepted(Frozen):
    seq: int  # the log position that reflects the request


class Fork(Frozen):
    at_seq: int = Field(ge=1)


class FileList(Frozen):
    entries: tuple[DirEntry, ...]


class Diff(Frozen):
    changes: tuple[FileChange, ...]


class ModelInfo(Frozen):
    name: str  # what a session's `config.model` refers to
    model: str  # the model id sent to the server
    backend: str
    context_window: int | None  # null when neither the configuration nor the server says
    slots: int | None


class Meta(Frozen):
    version: str
    models: tuple[ModelInfo, ...]
    auth: Literal["api_key", "none"]
    default_config: SessionConfig
    limits: Limits
