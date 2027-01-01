"""Request and response bodies of the HTTP API that are not already contract types."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field, JsonValue

from singletree.config import Limits
from singletree.events import Check, Delivery, Event, Frozen, SessionConfig
from singletree.protocols import (
    DirEntry,
    FileChange,
    Note,
    RunOutcome,
    SessionRecord,
    SessionStatus,
)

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


class FamilySession(Frozen):
    id: str
    parent_id: str | None  # a session earlier in the list; null for the root, and only for it
    # Set on a root whose parent was deleted, which is a fork like the others in all else.
    forked_at_seq: int | None
    title: str
    created_at: datetime
    updated_at: datetime
    status: SessionStatus
    head_seq: int
    # The first message after `forked_at_seq`: what was copied from the parent is not counted.
    first_message: str | None
    first_message_seq: int | None
    # How the run ended that answered it: the first `run.completed` after it was delivered.
    first_run: RunOutcome | None
    # The same for the first message after `forked_at_seq` in the log of the parent: how the
    # session that this one was forked from went on.
    left_run: RunOutcome | None


class SessionFamily(Frozen):
    root_id: str
    truncated: bool  # the family has more sessions than one answer holds
    sessions: tuple[FamilySession, ...]  # a parent comes before its forks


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


class MemoryList(Frozen):
    memories: tuple[Note, ...]  # newest first
    next_before: str | None  # pass as `before` for the next page; null on the last page


class AddMemory(Frozen):
    text: str = Field(min_length=1)


class ModelInfo(Frozen):
    name: str  # what a session's `config.model` refers to
    model: str  # the model id sent to the server
    backend: str
    context_window: int | None  # null when neither the configuration nor the server says
    slots: int | None


class WebTools(Frozen):
    """Which web tools a session may ask for, with `config.features.web`."""

    fetch: bool
    search: bool


class McpServerInfo(Frozen):
    name: str  # what a session's `config.features.mcp` lists
    tools: tuple[str, ...]  # what a session would be offered now; empty while the server is away


class MetaLimits(Limits):
    """`[limits]`, and the limits a client needs that are set with their feature."""

    max_note_chars: int  # `memory.max_note_chars`


class Meta(Frozen):
    version: str
    models: tuple[ModelInfo, ...]
    auth: Literal["api_key", "none", "oidc"]
    default_config: SessionConfig
    limits: MetaLimits
    web: WebTools
    memory: bool  # whether a session may ask for notes kept across sessions
    mcp: tuple[McpServerInfo, ...]


class AuthConfig(Frozen):
    """How this server signs people in: what the interface asks before anyone is."""

    auth: Literal["api_key", "none", "oidc"]
    provider: str | None  # what to call the identity provider; null without one


class SignedInUser(Frozen):
    email: str
    name: str
    tenant_id: str
    expires_at: datetime  # of this browser's sign-in
