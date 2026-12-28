"""The overview of the admin page: what the store holds and what this process has counted.

The page asks for it every few seconds, so one answer is shared by those who ask within a
moment of each other, and making it costs a few grouped reads and nothing per user.
"""

from __future__ import annotations

import functools
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Literal

from prometheus_client import Counter, Histogram
from prometheus_client.samples import Sample
from pydantic import JsonValue

from singletree import __version__
from singletree.protocols import DayUsage, TenantUsage
from singletree.server.adminschemas import (
    DailyLimits,
    LiveEntry,
    ModelState,
    Overview,
    SandboxCounts,
    ServerFacts,
    SessionCounts,
    SinceStart,
    UserCounts,
)
from singletree.server.state import AppState
from singletree.server.system import model_info, probe_capabilities
from singletree.store.migrations import load_migrations
from singletree.store.usage import Counts

_FRESH_S = 2.0  # how old an answer may be
_LIVE_SHOWN = 50
_NO_USAGE = TenantUsage(**Counts()._asdict())


async def recent_overview(state: AppState) -> Overview:
    recent = state.recent_overview
    async with recent.making:
        now = time.monotonic()
        if recent.overview is None or now - recent.made_at >= _FRESH_S:
            recent.overview = await _make(state)
            recent.made_at = now
        return recent.overview


async def _make(state: AppState) -> Overview:
    config, store = state.runtime.config, state.runtime.store
    now = datetime.now(UTC)
    today = now.date()
    tenants = await store.count_tenants(today)
    active = await store.count_active_tenants(today)
    live = await store.read_live_sessions(limit=_LIVE_SHOWN)
    used = (await store.read_days(since=today, until=today)).get(today)
    checks = await state.readiness.checks()
    sandboxes = state.metrics.registry.get_sample_value("singletree_sandboxes_running")
    kind = _store_kind(config.database_url)
    return Overview(
        generated_at=now,
        users=UserCounts(
            **tenants.model_dump(),
            active_now=live.tenants,
            active_today=active.today,
            active_7d=active.week,
            active_30d=active.month,
        ),
        sessions=SessionCounts(total=live.total, queued=live.queued, running=live.running),
        today=usage_of(used),
        live=tuple(
            LiveEntry(
                session_id=session.session_id,
                user_id=session.tenant_id,
                user_name=session.tenant_name,
                status=session.status,
                since=session.since,
            )
            for session in live.oldest
        ),
        models=await _models(state, checks),
        sandboxes=SandboxCounts(
            running=int(sandboxes) if checks["sandbox"] and sandboxes is not None else None,
            max=config.sandbox.max_running,
        ),
        server=ServerFacts(
            version=__version__,
            started_at=state.started_at,
            store=kind,
            schema_version=_schema_version(kind),
            role=config.role,
            auth=config.auth,
            retention_days=config.retention_days,
            daily_limits=DailyLimits(
                tokens_per_user=config.limits.max_daily_tokens_per_tenant,
                runs_per_user=config.limits.max_daily_runs_per_tenant,
            ),
        ),
        since_start=_since_start(state),
    )


def usage_of(used: DayUsage | None) -> TenantUsage:
    """What was used on a day, without who was active; nothing when nothing was counted."""
    if used is None:
        return _NO_USAGE
    return TenantUsage(**used.model_dump(exclude={"active_tenants"}))


async def _models(state: AppState, checks: Mapping[str, bool]) -> tuple[ModelState, ...]:
    registry = state.runtime.models
    stats = state.runtime.scheduler.stats()
    # A process with role `api` makes no model calls: it has no number of them, not zero.
    calls_here = state.runtime.config.role != "api"
    found = []
    for name in registry.names():
        endpoint, client = registry.get(name)
        ready = checks[f"model:{name}"]
        # Only of a server that answers: asking one that is down would hold up the page.
        capabilities = await probe_capabilities(endpoint, client) if ready else None
        info = model_info(endpoint, capabilities)
        held = stats.get(name)
        found.append(
            ModelState(
                name=name,
                model=info.model,
                backend=info.backend,
                ready=ready,
                slots=_number(held, "slots") or info.slots,
                busy=_number(held, "running") if calls_here else None,
                waiting=_number(held, "waiting") if calls_here else None,
            )
        )
    return tuple(found)


def _number(stats: JsonValue, key: str) -> int | None:
    """One number of the scheduler's stats of an endpoint, when it has it."""
    value = stats.get(key) if isinstance(stats, dict) else None
    return value if isinstance(value, int) else None


def _store_kind(database_url: str) -> Literal["memory", "sqlite", "postgres"]:
    scheme = database_url.partition(":")[0]
    if scheme == "memory":
        return "memory"
    return "sqlite" if scheme == "sqlite" else "postgres"


@functools.cache
def _schema_version(kind: Literal["memory", "sqlite", "postgres"]) -> int | None:
    """What the database was brought to when this process started."""
    return None if kind == "memory" else load_migrations(kind)[-1].version


def _since_start(state: AppState) -> SinceStart:
    metrics = state.metrics
    calls_here = state.runtime.config.role != "api"
    answered = _samples(metrics.http_requests)
    calls = _samples(metrics.model_calls)
    failures = [s for s in calls if s.labels["outcome"] not in ("ok", "cancelled")]
    return SinceStart(
        requests=_sum(answered),
        server_errors=_sum([s for s in answered if s.labels["status"].startswith("5")]),
        rate_limited=_sum([s for s in answered if s.labels["status"] == "429"]),
        quota_refused=_sum(_samples(metrics.quota_refusals)),
        model_calls=_sum(calls) if calls_here else None,
        model_failures=_sum(failures) if calls_here else None,
        model_timeouts=(
            _sum([s for s in calls if s.labels["outcome"] == "timeout"]) if calls_here else None
        ),
        first_token_ms_avg=_average_ms(metrics.model_first_token_seconds),
        model_call_ms_avg=_average_ms(metrics.model_call_seconds),
    )


def _samples(metric: Counter | Histogram, suffix: str = "_total") -> list[Sample]:
    """The samples of one metric, over all its labels, as `/metrics` would serve them."""
    return [s for family in metric.collect() for s in family.samples if s.name.endswith(suffix)]


def _sum(samples: list[Sample]) -> int:
    return int(sum(sample.value for sample in samples))


def _average_ms(seconds: Histogram) -> int | None:
    """None until something was timed."""
    count = sum(sample.value for sample in _samples(seconds, "_count"))
    if not count:
        return None
    return round(sum(sample.value for sample in _samples(seconds, "_sum")) / count * 1000)
