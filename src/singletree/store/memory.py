"""In-memory EventStore. The reference for store semantics, and what tests and `memory://` use."""

from __future__ import annotations

import time
from bisect import bisect_right
from collections import Counter, defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from operator import add, gt, lt

from singletree.emails import compared
from singletree.events import (
    Event,
    EventData,
    MessageDelivered,
    RunCompleted,
    SessionConfig,
    SessionCreated,
    UserMessage,
)
from singletree.ids import new_id
from singletree.protocols import (
    FIRST_MESSAGE_CHARS,
    ActiveTenants,
    AdminSession,
    ApiKey,
    BrowserSession,
    DayUsage,
    FamilyMember,
    LeaseLost,
    LiveSession,
    LiveSessions,
    Note,
    NoteAuthor,
    NotFound,
    PendingSignIn,
    RunOutcome,
    SeqConflict,
    SessionRecord,
    SessionStatus,
    Tenant,
    TenantCounts,
    TenantPage,
    TenantPlace,
    TenantSort,
    TenantStats,
    TenantUsage,
    tenant_place,
)
from singletree.store.keys import (
    ADMIN_CODE_PREFIX,
    ADMIN_SESSION_PREFIX,
    SIGNIN_SESSION_PREFIX,
    SIGNIN_STATE_PREFIX,
    hash_secret,
    new_secret,
    secret_prefix,
)
from singletree.store.usage import Counts, counts_of, first_of


@dataclass(slots=True)
class _Session:
    id: str
    tenant_id: str
    title: str
    config: SessionConfig
    created_at: datetime
    updated_at: datetime
    parent_id: str | None
    forked_at_seq: int | None
    events: list[Event] = field(default_factory=list)
    pending: bool = False
    waiting: bool = False
    lease_owner: str | None = None
    lease_until: float = 0.0
    dedupe: dict[str, tuple[int, int]] = field(default_factory=dict)
    # What `list_family` looks for in the log, by seq, so that it does not read through it.
    messages: list[tuple[int, UserMessage]] = field(default_factory=list)
    deliveries: dict[str, list[tuple[int, MessageDelivered]]] = field(default_factory=dict)
    run_ends: list[tuple[int, RunCompleted]] = field(default_factory=list)


def _first_after[T](entries: Sequence[tuple[int, T]], seq: int) -> tuple[int, T] | None:
    """The first of these entries, which are in the order of their seqs, that is after `seq`."""
    at = bisect_right(entries, seq, key=lambda entry: entry[0])
    return entries[at] if at < len(entries) else None


def _was_active(counts: Counts) -> bool:
    return counts.sessions > 0 or counts.runs > 0


def _finds(search: str, tenant: Tenant) -> bool:
    return search in tenant.name.casefold() or search in compared(tenant.email or "")


def _answer(s: _Session, message: tuple[int, UserMessage] | None) -> RunOutcome | None:
    """How the run ended that answered a message of this log: the first `run.completed` after
    the message was delivered."""
    if message is None:
        return None
    seq, data = message
    delivered = _first_after(s.deliveries.get(data.message_id, ()), seq)
    ended = _first_after(s.run_ends, delivered[0]) if delivered else None
    return RunOutcome(status=ended[1].status, verified=ended[1].verified) if ended else None


class MemoryStore:
    def __init__(
        self,
        *,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        monotonic: Callable[[], float] = time.monotonic,
        max_leased_per_tenant: int | None = None,
    ) -> None:
        """`max_leased_per_tenant` is how many sessions of one tenant `claim` lets workers
        hold at once; None is any number."""
        self._now = now
        self._monotonic = monotonic
        self._max_leased_per_tenant = max_leased_per_tenant
        self._sessions: dict[str, _Session] = {}
        self._tenants: dict[str, Tenant] = {}
        self._keys: dict[str, ApiKey] = {}  # secret hash -> key
        self._usage: defaultdict[tuple[str, date], Counts] = defaultdict(Counts)
        self._deleted: dict[str, str] = {}  # session whose files are still there -> tenant
        self._notes: dict[str, Note] = {}  # id -> note
        self._admin_codes: dict[str, tuple[str, datetime]] = {}  # hash -> address, expiry
        self._admin_sessions: dict[str, AdminSession] = {}  # token hash -> session
        # state hash -> the hash of the browser's secret, the sign-in, expiry
        self._pending_sign_ins: dict[str, tuple[str, PendingSignIn, datetime]] = {}
        self._browser_sessions: dict[str, BrowserSession] = {}  # token hash -> session

    async def migrate(self) -> None:
        return None

    async def close(self) -> None:
        return None

    # ---- tenants and keys

    async def create_tenant(self, name: str, *, email: str | None = None) -> Tenant:
        tenant = Tenant(id=new_id("ten"), name=name, created_at=self._now(), email=email)
        self._tenants[tenant.id] = tenant
        return tenant

    async def set_tenant_email(self, tenant_id: str, email: str | None) -> None:
        if tenant_id not in self._tenants:
            raise NotFound(f"tenant {tenant_id}")
        self._tenants[tenant_id] = self._tenants[tenant_id].model_copy(update={"email": email})

    async def get_tenant(self, tenant_id: str) -> Tenant | None:
        return self._tenants.get(tenant_id)

    async def get_tenant_by_name(self, name: str) -> Tenant | None:
        return next((t for t in self._tenants.values() if t.name == name), None)

    async def list_tenants(self) -> list[Tenant]:
        return sorted(self._tenants.values(), key=lambda t: (t.created_at, t.id))

    async def delete_tenant(self, tenant_id: str) -> bool:
        if tenant_id not in self._tenants:
            raise NotFound(f"tenant {tenant_id}")
        if any(s.tenant_id == tenant_id for s in self._sessions.values()):
            return False
        del self._tenants[tenant_id]
        self._keys = {h: k for h, k in self._keys.items() if k.tenant_id != tenant_id}
        self._browser_sessions = {
            h: s for h, s in self._browser_sessions.items() if s.tenant_id != tenant_id
        }
        self._notes = {i: n for i, n in self._notes.items() if n.tenant_id != tenant_id}
        for used in [used for used in self._usage if used[0] == tenant_id]:
            del self._usage[used]
        return True

    async def create_api_key(self, tenant_id: str, *, label: str = "") -> tuple[ApiKey, str]:
        if tenant_id not in self._tenants:
            raise NotFound(f"tenant {tenant_id}")
        secret = new_secret()
        key = ApiKey(
            id=new_id("key"),
            tenant_id=tenant_id,
            label=label,
            prefix=secret_prefix(secret),
            created_at=self._now(),
        )
        self._keys[hash_secret(secret)] = key
        return key, secret

    async def get_api_key(self, key_id: str) -> ApiKey | None:
        return next((k for k in self._keys.values() if k.id == key_id), None)

    async def resolve_api_key(self, secret: str) -> ApiKey | None:
        key, today = self._keys.get(hash_secret(secret)), self._now().date()
        if key is not None and key.last_used_on != today:
            key = key.model_copy(update={"last_used_on": today})
            self._keys[hash_secret(secret)] = key
        return key

    async def revoke_api_key(self, key_id: str) -> None:
        kept = {h: k for h, k in self._keys.items() if k.id != key_id}
        if len(kept) == len(self._keys):
            raise NotFound(f"key {key_id}")
        self._keys = kept

    async def list_api_keys(self, tenant_id: str) -> list[ApiKey]:
        keys = [k for k in self._keys.values() if k.tenant_id == tenant_id]
        return sorted(keys, key=lambda k: k.created_at)

    # ---- notes

    async def add_note(
        self,
        tenant_id: str,
        text: str,
        *,
        written_by: NoteAuthor,
        session_id: str | None = None,
        limit: int,
    ) -> tuple[Note, bool] | None:
        if tenant_id not in self._tenants:
            raise NotFound(f"tenant {tenant_id}")
        kept = [note for note in self._notes.values() if note.tenant_id == tenant_id]
        if (same := next((note for note in kept if note.text == text), None)) is not None:
            return same, False
        if len(kept) >= limit:
            return None
        note = Note(
            id=new_id("note"),
            tenant_id=tenant_id,
            text=text,
            created_at=self._now(),
            written_by=written_by,
            session_id=session_id,
        )
        self._notes[note.id] = note
        return note, True

    async def list_notes(
        self, tenant_id: str, *, limit: int | None = None, before: str | None = None
    ) -> list[Note]:
        ids = sorted(
            (
                i
                for i, note in self._notes.items()
                if note.tenant_id == tenant_id and (before is None or i < before)
            ),
            reverse=True,
        )
        return [self._notes[i] for i in ids[:limit]]

    async def delete_note(self, tenant_id: str, note_id: str) -> bool:
        note = self._notes.get(note_id)
        if note is None or note.tenant_id != tenant_id:
            return False
        del self._notes[note_id]
        return True

    async def delete_notes(self, tenant_id: str) -> None:
        self._notes = {i: n for i, n in self._notes.items() if n.tenant_id != tenant_id}

    # ---- sessions

    def _leased(self, s: _Session) -> bool:
        return s.lease_owner is not None and s.lease_until > self._monotonic()

    def _status(self, s: _Session) -> SessionStatus:
        if self._leased(s):
            return "running"
        if s.pending:
            return "queued"
        return "waiting" if s.waiting else "idle"

    def _record(self, s: _Session) -> SessionRecord:
        return SessionRecord(
            id=s.id,
            tenant_id=s.tenant_id,
            title=s.title,
            status=self._status(s),
            config=s.config,
            head_seq=len(s.events),
            created_at=s.created_at,
            updated_at=s.updated_at,
            parent_id=s.parent_id,
            forked_at_seq=s.forked_at_seq,
        )

    def _require(self, session_id: str) -> _Session:
        try:
            return self._sessions[session_id]
        except KeyError:
            raise NotFound(f"session {session_id}") from None

    def _store(self, s: _Session, events: Sequence[EventData], now: datetime) -> list[Event]:
        stored = [
            Event(session_id=s.id, seq=len(s.events) + i + 1, ts=now, data=data)
            for i, data in enumerate(events)
        ]
        s.events.extend(stored)
        s.updated_at = now
        for event in stored:
            match event.data:
                case UserMessage():
                    s.messages.append((event.seq, event.data))
                case MessageDelivered(message_id=message_id):
                    s.deliveries.setdefault(message_id, []).append((event.seq, event.data))
                case RunCompleted():
                    s.run_ends.append((event.seq, event.data))
        return stored

    def _count(self, tenant_id: str, now: datetime, counts: Counts) -> None:
        used = tenant_id, now.date()
        self._usage[used] = Counts(*map(add, self._usage[used], counts))

    async def create_session(
        self,
        tenant_id: str,
        config: SessionConfig,
        *,
        title: str = "",
        parent_id: str | None = None,
        forked_at_seq: int | None = None,
        events: Sequence[EventData] = (),
    ) -> SessionRecord:
        if tenant_id not in self._tenants:
            raise NotFound(f"tenant {tenant_id}")
        now = self._now()
        s = _Session(
            id=new_id("ses"),
            tenant_id=tenant_id,
            title=title,
            config=config,
            created_at=now,
            updated_at=now,
            parent_id=parent_id,
            forked_at_seq=forked_at_seq,
        )
        created = SessionCreated(config=config, parent_id=parent_id, forked_at_seq=forked_at_seq)
        self._store(s, [created, *events], now)
        self._sessions[s.id] = s
        self._count(tenant_id, now, Counts(sessions=1))
        return self._record(s)

    async def get_session(
        self, session_id: str, *, tenant_id: str | None = None
    ) -> SessionRecord | None:
        s = self._sessions.get(session_id)
        if s is None or (tenant_id is not None and s.tenant_id != tenant_id):
            return None
        return self._record(s)

    async def list_sessions(
        self, tenant_id: str, *, limit: int = 50, before: str | None = None
    ) -> list[SessionRecord]:
        ids = sorted(
            (i for i, s in self._sessions.items() if s.tenant_id == tenant_id), reverse=True
        )
        if before is not None:
            ids = [i for i in ids if i < before]
        return [self._record(self._sessions[i]) for i in ids[:limit]]

    async def count_sessions(self, tenant_id: str) -> int:
        return sum(1 for s in self._sessions.values() if s.tenant_id == tenant_id)

    async def list_family(
        self, tenant_id: str, session_id: str, *, limit: int
    ) -> list[FamilyMember]:
        owned = {i: s for i, s in self._sessions.items() if s.tenant_id == tenant_id}
        if session_id not in owned:
            return []
        root = owned[session_id]
        while root.parent_id is not None and root.parent_id in owned:
            root = owned[root.parent_id]
        forks: defaultdict[str | None, list[_Session]] = defaultdict(list)
        for s in owned.values():
            forks[s.parent_id].append(s)
        family: list[_Session] = []
        generation = [root]
        while generation and len(family) < limit:
            family += sorted(generation, key=lambda s: (s.forked_at_seq or 0, s.created_at, s.id))
            generation = [fork for s in generation for fork in forks[s.id]]
        return [
            self._member(s, owned.get(s.parent_id) if s.parent_id is not None else None)
            for s in family[:limit]
        ]

    def _member(self, s: _Session, parent: _Session | None) -> FamilyMember:
        forked_at = s.forked_at_seq or 0
        message = _first_after(s.messages, forked_at)
        return FamilyMember(
            session=self._record(s),
            first_message=message[1].text[:FIRST_MESSAGE_CHARS] if message else None,
            first_message_seq=message[0] if message else None,
            first_run=_answer(s, message),
            left_run=_answer(parent, _first_after(parent.messages, forked_at)) if parent else None,
        )

    def _is_idle(self, s: _Session, before: datetime) -> bool:
        return s.updated_at < before and self._status(s) in ("idle", "waiting")

    async def list_idle_sessions(self, before: datetime, *, limit: int) -> list[str]:
        idle = [s for s in self._sessions.values() if self._is_idle(s, before)]
        return [s.id for s in sorted(idle, key=lambda s: s.updated_at)[:limit]]

    async def delete_session(self, session_id: str, *, idle_since: datetime | None = None) -> bool:
        s = self._sessions.get(session_id)
        if s is None or (idle_since is not None and not self._is_idle(s, idle_since)):
            return False
        del self._sessions[session_id]
        self._deleted[session_id] = s.tenant_id
        return True

    async def list_deleted_sessions(self, tenant_id: str | None = None) -> list[str]:
        return [i for i, owner in self._deleted.items() if tenant_id in (None, owner)]

    async def forget_session(self, session_id: str) -> None:
        self._deleted.pop(session_id, None)

    async def set_title(self, session_id: str, title: str) -> None:
        self._require(session_id).title = title

    # ---- the log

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
        s = self._require(session_id)
        if dedupe_key is not None and dedupe_key in s.dedupe:
            start, end = s.dedupe[dedupe_key]
            return s.events[start:end]
        if writer is not None and not (s.lease_owner == writer and self._leased(s)):
            raise LeaseLost(session_id)
        if expected_seq is not None and expected_seq != len(s.events):
            raise SeqConflict(len(s.events))
        start, now = len(s.events), self._now()
        stored = self._store(s, events, now)
        if counts := counts_of(events):
            self._count(s.tenant_id, now, counts)
        if dedupe_key is not None:
            s.dedupe[dedupe_key] = (start, len(s.events))
        if wake:
            s.pending = True
        return stored

    async def read(
        self, session_id: str, *, after_seq: int = 0, limit: int | None = None
    ) -> list[Event]:
        events = self._require(session_id).events[after_seq:]
        return events if limit is None else events[:limit]

    # ---- work queue

    async def claim(self, worker_id: str, *, lease_s: float, limit: int = 1) -> list[str]:
        now = self._monotonic()
        cap = self._max_leased_per_tenant
        leased = Counter(s.tenant_id for s in self._sessions.values() if self._leased(s))
        claimed: list[str] = []
        for s in sorted(self._sessions.values(), key=lambda s: s.updated_at):
            if len(claimed) >= limit:
                break
            if not s.pending or self._leased(s):
                continue
            if cap is not None and leased[s.tenant_id] >= cap:
                continue  # it waits for one of its tenant's sessions; others go past it
            s.lease_owner, s.lease_until = worker_id, now + lease_s
            leased[s.tenant_id] += 1
            claimed.append(s.id)
        return claimed

    async def heartbeat(self, session_id: str, worker_id: str, *, lease_s: float) -> bool:
        s = self._sessions.get(session_id)
        if s is None or s.lease_owner != worker_id:
            return False
        s.lease_until = self._monotonic() + lease_s
        return True

    async def release(
        self, session_id: str, worker_id: str, *, seen_seq: int, waiting: bool = False
    ) -> None:
        s = self._sessions.get(session_id)
        if s is None or s.lease_owner != worker_id:
            return
        s.lease_owner, s.lease_until = None, 0.0
        s.pending = len(s.events) > seen_seq
        s.waiting = waiting and not s.pending

    async def count_active(self, tenant_id: str) -> int:
        return sum(
            1
            for s in self._sessions.values()
            if s.tenant_id == tenant_id and self._status(s) in ("queued", "running")
        )

    async def read_usage(self, tenant_id: str, *, since: date, until: date) -> TenantUsage:
        total = Counts()
        for (tenant, day), counts in self._usage.items():
            if tenant == tenant_id and since <= day <= until:
                total = Counts(*map(add, total, counts))
        return TenantUsage(**total._asdict())

    # ---- the admin page

    async def count_tenants(self, today: date) -> TenantCounts:
        created = [tenant.created_at.date() for tenant in self._tenants.values()]
        return TenantCounts(
            total=len(created),
            with_email=sum(tenant.email is not None for tenant in self._tenants.values()),
            new_today=sum(day >= today for day in created),
            new_7d=sum(day >= first_of(today, 7) for day in created),
            new_30d=sum(day >= first_of(today, 30) for day in created),
        )

    async def count_active_tenants(self, today: date) -> ActiveTenants:
        last: dict[str, date] = {}
        for (tenant_id, day), counts in self._usage.items():
            if first_of(today, 30) <= day <= today and _was_active(counts):
                last[tenant_id] = max(day, last.get(tenant_id, day))
        return ActiveTenants(
            today=sum(day == today for day in last.values()),
            week=sum(day >= first_of(today, 7) for day in last.values()),
            month=len(last),
        )

    async def read_live_sessions(self, *, limit: int) -> LiveSessions:
        records = [(s, self._status(s)) for s in self._sessions.values()]
        live = sorted(
            ((s, status) for s, status in records if status in ("queued", "running")),
            key=lambda found: (found[0].updated_at, found[0].id),
        )
        return LiveSessions(
            total=len(records),
            queued=sum(status == "queued" for _, status in live),
            running=sum(status == "running" for _, status in live),
            tenants=len({s.tenant_id for s, _ in live}),
            oldest=tuple(
                LiveSession(
                    session_id=s.id,
                    tenant_id=s.tenant_id,
                    tenant_name=self._tenants[s.tenant_id].name,
                    status="running" if status == "running" else "queued",
                    since=s.updated_at,
                )
                for s, status in live[:limit]
            ),
        )

    async def read_days(
        self, *, since: date, until: date, tenant_id: str | None = None
    ) -> dict[date, DayUsage]:
        totals: defaultdict[date, Counts] = defaultdict(Counts)
        active: Counter[date] = Counter()
        for (tenant, day), counts in self._usage.items():
            if since <= day <= until and tenant_id in (None, tenant):
                totals[day] = Counts(*map(add, totals[day], counts))
                active[day] += _was_active(counts)
        return {
            day: DayUsage(active_tenants=active[day], **counts._asdict())
            for day, counts in totals.items()
        }

    async def count_new_tenants(self, *, since: date, until: date) -> dict[date, int]:
        days = (tenant.created_at.date() for tenant in self._tenants.values())
        return dict(Counter(day for day in days if since <= day <= until))

    async def read_tenant_stats(self, *, today: date, tenant_id: str) -> TenantStats | None:
        tenant = self._tenants.get(tenant_id)
        return None if tenant is None else self._stats(tenant, today)

    async def page_tenant_stats(
        self,
        *,
        today: date,
        search: str,
        sort: TenantSort,
        descending: bool,
        after: TenantPlace | None,
        limit: int,
    ) -> TenantPage:
        everyone = [self._stats(tenant, today) for tenant in self._tenants.values()]
        found = [stats for stats in everyone if _finds(search, stats.tenant)]
        ordered = sorted(found, key=lambda stats: tenant_place(stats, sort), reverse=descending)
        if after is not None:
            beyond = lt if descending else gt
            ordered = [stats for stats in ordered if beyond(tenant_place(stats, sort), after)]
        return TenantPage(total=len(everyone), matching=len(found), stats=tuple(ordered[:limit]))

    def _stats(self, tenant: Tenant, today: date) -> TenantStats:
        usage = {day: c for (owner, day), c in self._usage.items() if owner == tenant.id}
        recent = [c for day, c in usage.items() if first_of(today, 30) <= day <= today]
        sessions = [s for s in self._sessions.values() if s.tenant_id == tenant.id]
        return TenantStats(
            tenant=tenant,
            last_active_day=max((day for day, c in usage.items() if _was_active(c)), default=None),
            active_now=any(self._status(s) in ("queued", "running") for s in sessions),
            sessions=len(sessions),
            keys=sum(key.tenant_id == tenant.id for key in self._keys.values()),
            runs_30d=sum(c.runs for c in recent),
            tokens_30d=sum(c.prompt_tokens + c.completion_tokens for c in recent),
        )

    # ---- signing in to the admin page

    async def create_admin_code(self, email: str, *, ttl_s: float) -> tuple[str, datetime]:
        now = self._now()
        self._admin_codes = {h: c for h, c in self._admin_codes.items() if c[1] > now}
        code, expires_at = new_secret(ADMIN_CODE_PREFIX), now + timedelta(seconds=ttl_s)
        self._admin_codes[hash_secret(code)] = email, expires_at
        return code, expires_at

    async def redeem_admin_code(
        self, code: str, *, emails: Sequence[str], session_s: float
    ) -> tuple[AdminSession, str] | None:
        now = self._now()
        hashed = hash_secret(code)
        email, expires_at = self._admin_codes.get(hashed, ("", now))
        if expires_at <= now or email not in emails:
            return None
        del self._admin_codes[hashed]
        self._admin_sessions = {h: s for h, s in self._admin_sessions.items() if s.expires_at > now}
        session = AdminSession(
            email=email, created_at=now, expires_at=now + timedelta(seconds=session_s)
        )
        token = new_secret(ADMIN_SESSION_PREFIX)
        self._admin_sessions[hash_secret(token)] = session
        return session, token

    async def get_admin_session(self, token: str) -> AdminSession | None:
        session = self._admin_sessions.get(hash_secret(token))
        return session if session is not None and session.expires_at > self._now() else None

    async def delete_admin_session(self, token: str) -> None:
        self._admin_sessions.pop(hash_secret(token), None)

    async def list_admin_sessions(self) -> list[AdminSession]:
        now = self._now()
        return sorted(
            (s for s in self._admin_sessions.values() if s.expires_at > now),
            key=lambda s: (s.created_at, s.email),
        )

    async def delete_admin_signins(self, email: str) -> tuple[int, int]:
        now = self._now()
        sessions = sum(
            s.email == email and s.expires_at > now for s in self._admin_sessions.values()
        )
        codes = sum(owner == email and until > now for owner, until in self._admin_codes.values())
        self._admin_sessions = {h: s for h, s in self._admin_sessions.items() if s.email != email}
        self._admin_codes = {h: c for h, c in self._admin_codes.items() if c[0] != email}
        return sessions, codes

    async def keep_admin_signins(self, emails: Sequence[str]) -> None:
        self._admin_sessions = {h: s for h, s in self._admin_sessions.items() if s.email in emails}
        self._admin_codes = {h: c for h, c in self._admin_codes.items() if c[0] in emails}

    # ---- signing in through an identity provider

    async def tenant_for_email(self, email: str, *, name: str) -> Tenant:
        for tenant in await self.list_tenants():
            if tenant.email is not None and compared(tenant.email) == email:
                return tenant
        return await self.create_tenant(name, email=email)

    async def create_pending_sign_in(
        self, pending: PendingSignIn, *, browser: str, ttl_s: float
    ) -> str:
        now = self._now()
        self._pending_sign_ins = {h: p for h, p in self._pending_sign_ins.items() if p[2] > now}
        state = new_secret(SIGNIN_STATE_PREFIX)
        expires_at = now + timedelta(seconds=ttl_s)
        self._pending_sign_ins[hash_secret(state)] = hash_secret(browser), pending, expires_at
        return state

    async def redeem_pending_sign_in(self, state: str, *, browser: str) -> PendingSignIn | None:
        hashed = hash_secret(state)
        found = self._pending_sign_ins.get(hashed)
        if found is None:
            return None
        left_from, pending, expires_at = found
        if expires_at <= self._now() or left_from != hash_secret(browser):
            return None
        del self._pending_sign_ins[hashed]
        return pending

    async def create_browser_session(
        self, tenant_id: str, *, email: str, name: str, verified: bool, session_s: float
    ) -> tuple[BrowserSession, str]:
        if tenant_id not in self._tenants:
            raise NotFound(f"tenant {tenant_id}")
        now = self._now()
        self._browser_sessions = {
            h: s for h, s in self._browser_sessions.items() if s.expires_at > now
        }
        session = BrowserSession(
            tenant_id=tenant_id,
            email=email,
            name=name,
            verified=verified,
            created_at=now,
            expires_at=now + timedelta(seconds=session_s),
        )
        token = new_secret(SIGNIN_SESSION_PREFIX)
        self._browser_sessions[hash_secret(token)] = session
        return session, token

    async def get_browser_session(self, token: str) -> BrowserSession | None:
        session = self._browser_sessions.get(hash_secret(token))
        return session if session is not None and session.expires_at > self._now() else None

    async def delete_browser_session(self, token: str) -> None:
        self._browser_sessions.pop(hash_secret(token), None)

    async def list_browser_sessions(self) -> list[BrowserSession]:
        now = self._now()
        return sorted(
            (s for s in self._browser_sessions.values() if s.expires_at > now),
            key=lambda s: (s.created_at, s.email),
        )

    async def delete_browser_sessions(
        self, *, email: str | None = None, tenant_id: str | None = None
    ) -> int:
        now = self._now()
        ended = {
            h: s
            for h, s in self._browser_sessions.items()
            if s.email == email or s.tenant_id == tenant_id
        }
        for token_hash in ended:
            del self._browser_sessions[token_hash]
        return sum(session.expires_at > now for session in ended.values())
