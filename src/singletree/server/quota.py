"""What a tenant may use in a day: the deployment's stand-in for a spend cap."""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta

from singletree.server.errors import ApiError, retry_after
from singletree.server.state import AppState


async def quota_refusal(state: AppState, tenant_id: str) -> ApiError | None:
    """The answer to a message of a tenant that has used up its tokens or its runs for today,
    or None while it has some left.

    What is counted is what has happened: a run in progress adds to it with every model call,
    and may go on after the limit is reached. So a tenant can pass the limit by what its
    sessions at work still do, which their number and their budgets bound."""
    limits = state.runtime.config.limits
    if limits.max_daily_tokens_per_tenant is None and limits.max_daily_runs_per_tenant is None:
        return None
    now = datetime.now(UTC)
    today = now.date()
    used = await state.runtime.store.read_usage(tenant_id, since=today, until=today)
    for quota, amount, limit in (
        ("tokens", used.prompt_tokens + used.completion_tokens, limits.max_daily_tokens_per_tenant),
        ("runs", used.runs, limits.max_daily_runs_per_tenant),
    ):
        if limit is not None and amount >= limit:
            state.metrics.quota_refusals.labels(quota).inc()
            resets = datetime.combine(today + timedelta(days=1), time(), UTC)
            return ApiError(
                429,
                "daily_quota_used",
                f"this tenant has used {amount:,} {quota} today and may use {limit:,} a day; "
                f"it can send messages again from {resets:%Y-%m-%d %H:%M} UTC",
                headers=retry_after((resets - now).total_seconds()),
            )
    return None
