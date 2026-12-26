"""Deleting for good: a session, a tenant, and the sessions nobody has used for long."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import NamedTuple

from singletree.protocols import EventStore, SandboxProvider

logger = logging.getLogger(__name__)

_PAGE = 200
_SWEEP_EVERY_S = 3600.0
# Between two sessions of a sweep. Deleting a long log keeps SQLite's only writer for some
# tenths of a second, and the server's own writes must get their turn in between.
_PAUSE_S = 0.1


async def delete_session(store: EventStore, sandboxes: SandboxProvider, session_id: str) -> None:
    """The sandbox goes first, with the workspace and its snapshots: if destroying it fails the
    session is still there to retry on, where the other order could leave a workspace nothing
    refers to."""
    await sandboxes.destroy(session_id)
    await store.delete_session(session_id)


class DeletedTenant(NamedTuple):
    sessions: int
    keys: int


async def delete_tenant(
    store: EventStore, sandboxes: SandboxProvider, tenant_id: str
) -> DeletedTenant:
    """Delete everything of a tenant. The keys go first, so that nothing new comes in while its
    sessions are deleted, and the tenant last: if a step fails, the same call goes on from
    there."""
    keys = await store.list_api_keys(tenant_id)
    for key in keys:
        await store.revoke_api_key(key.id)
    sessions = 0
    while page := await store.list_sessions(tenant_id, limit=_PAGE):
        for session in page:
            await delete_session(store, sandboxes, session.id)
        sessions += len(page)
    await store.delete_tenant(tenant_id)
    return DeletedTenant(sessions, len(keys))


async def delete_idle_sessions(
    store: EventStore, sandboxes: SandboxProvider, before: datetime
) -> int:
    """Delete the sessions whose log last grew before this moment, one at a time, and return
    how many. One that cannot be deleted is logged and left for the next sweep."""
    deleted = 0
    failed: set[str] = set()
    while page := [
        session_id
        for session_id in await store.list_idle_sessions(before, limit=_PAGE + len(failed))
        if session_id not in failed
    ]:
        for session_id in page:
            record = await store.get_session(session_id)
            # Somebody may have come back to it, or deleted it, since the page was read.
            if record is None or record.updated_at >= before:
                continue
            try:
                await delete_session(store, sandboxes, session_id)
            except Exception:
                logger.exception(
                    "could not delete an idle session", extra={"session_id": session_id}
                )
                failed.add(session_id)
            else:
                deleted += 1
            await asyncio.sleep(_PAUSE_S)
    return deleted


async def sweep_idle_sessions(
    store: EventStore,
    sandboxes: SandboxProvider,
    *,
    retention_days: int,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> None:
    """Now and then every hour, delete the sessions idle for longer than `retention_days`.
    Runs until it is cancelled. Several processes may do this on one database: what one has
    deleted the others do not find."""
    while True:
        try:
            deleted = await delete_idle_sessions(
                store, sandboxes, now() - timedelta(days=retention_days)
            )
            if deleted:
                logger.info(
                    "deleted %d sessions idle for more than %d days", deleted, retention_days
                )
        except Exception:
            logger.exception("the sweep of idle sessions failed; the next one tries again")
        await asyncio.sleep(_SWEEP_EVERY_S)
