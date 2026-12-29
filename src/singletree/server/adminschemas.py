"""Request and response bodies of the admin page's routes, under /v1/admin.

The page calls a tenant a user. No answer holds anything a user or a model wrote: no message,
title, file name, file content or tool output, only counts, times, ids and, of a user, the
name, the email and the labels of their keys, which the operator gave them.
"""

from __future__ import annotations

import asyncio
import math
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Literal

from pydantic import Field

from singletree.events import Frozen
from singletree.protocols import TenantUsage


class SignIn(Frozen):
    # Of the sign-in link: 50 characters. Bounded so that nothing much longer is hashed. Left
    # out with `auth = "oidc"`, where the person signed in to the browser may come in.
    code: str | None = Field(default=None, max_length=200)


class SignedInAs(Frozen):
    email: str
    expires_at: datetime


class SignedIn(SignedInAs):
    token: str  # the Bearer secret of every other route here


class UserCounts(Frozen):
    total: int
    with_email: int
    new_today: int
    new_7d: int
    new_30d: int
    active_now: int
    active_today: int
    active_7d: int
    active_30d: int


class SessionCounts(Frozen):
    total: int
    queued: int
    running: int


class LiveEntry(Frozen):
    session_id: str
    user_id: str
    user_name: str
    status: Literal["queued", "running"]
    since: datetime


class ModelState(Frozen):
    name: str
    model: str
    backend: str
    ready: bool
    slots: int | None
    busy: int | None  # calls holding a slot, in this process
    waiting: int | None  # calls waiting for one, in this process


class SandboxCounts(Frozen):
    running: int | None  # None while what runs them does not answer
    max: int


class DailyLimits(Frozen):
    tokens_per_user: int | None
    runs_per_user: int | None


class ServerFacts(Frozen):
    version: str
    started_at: datetime
    store: Literal["memory", "sqlite", "postgres"]
    schema_version: int | None  # None for the memory store, which has no schema
    role: Literal["all", "api", "worker"]
    auth: Literal["api_key", "none", "oidc"]
    retention_days: int | None
    daily_limits: DailyLimits


class SinceStart(Frozen):
    """What this process has counted since it started. A process with role `api` makes no
    model calls, so those numbers are None there."""

    requests: int
    server_errors: int  # answers with a 5xx status
    rate_limited: int  # answers with status 429, for whatever limit
    quota_refused: int
    model_calls: int | None
    model_failures: int | None  # calls that ended neither well nor cancelled
    model_timeouts: int | None
    first_token_ms_avg: int | None
    model_call_ms_avg: int | None


class Overview(Frozen):
    generated_at: datetime
    users: UserCounts
    sessions: SessionCounts
    today: TenantUsage
    live: tuple[LiveEntry, ...]
    models: tuple[ModelState, ...]
    sandboxes: SandboxCounts
    server: ServerFacts
    since_start: SinceStart


class Day(TenantUsage):
    day: date
    active_users: int
    new_users: int


class Series(Frozen):
    days: tuple[Day, ...]  # oldest first, ending with today


class User(Frozen):
    id: str
    name: str
    email: str | None
    created_at: datetime
    last_active_day: date | None
    active_now: bool
    sessions: int
    keys: int
    runs_30d: int
    tokens_30d: int


class UserPage(Frozen):
    total: int
    matching: int
    users: tuple[User, ...]
    next_cursor: str | None


class UserKey(Frozen):
    label: str
    prefix: str
    created_at: datetime
    last_used_on: date | None


class UserDay(TenantUsage):
    day: date


class UserToday(Frozen):
    tokens: int  # prompt and completion
    runs: int


class UserDetail(Frozen):
    user: User
    keys: tuple[UserKey, ...]
    days: tuple[UserDay, ...]  # the last 30, oldest first
    today: UserToday


@dataclass(slots=True)
class RecentOverview:
    """The overview last made, which those who ask within a moment of each other share."""

    overview: Overview | None = None
    made_at: float = -math.inf  # on the monotonic clock
    making: asyncio.Lock = field(default_factory=asyncio.Lock)
