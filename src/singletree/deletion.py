"""Deleting for good: a session, a tenant, and the sessions nobody has used for long.

A session goes in two steps. First its row and its log, in one step of the store that also notes
that its files are still there; then its container, workspace and snapshots, and the note.

The row goes first because others may be making files for the session at that moment: a fork
that is being copied, the engine in the middle of a run, a request for a file. Each of them looks
again when it is done, finds the session gone and removes what it has made. So either they see
the deletion, or the deletion comes after them and finds their files. And whoever still has the
session open is told that it is gone, before anything of it is missing.

A note that stays, because the Docker daemon did not answer or the process died, is worked off by
the next sweep.
"""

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
    """Delete a session, or the files somebody has made for a deleted one since. When files
    cannot be removed, that is logged and the noted ones are left to the next sweep: for its user
    the session is gone either way."""
    await store.delete_session(session_id)
    await _try_to_remove_files(store, sandboxes, session_id)


class DeletedTenant(NamedTuple):
    sessions: int
    keys: int


async def delete_tenant(
    store: EventStore, sandboxes: SandboxProvider, tenant_id: str
) -> DeletedTenant:
    """Delete everything of a tenant. The keys and the sign-ins go first, so that nothing new
    comes in while its sessions are deleted, and the tenant last: if a step fails, the same call
    goes on from there."""
    keys = await store.list_api_keys(tenant_id)
    for key in keys:
        await store.revoke_api_key(key.id)
    await store.delete_browser_sessions(tenant_id=tenant_id)
    sessions = 0
    deleted = False
    while not deleted:
        for session in await store.list_sessions(tenant_id, limit=_PAGE):
            sessions += await store.delete_session(session.id)
        for session_id in await store.list_deleted_sessions(tenant_id):
            await _remove_files(store, sandboxes, session_id)
        # Not while there is a session: more than one page of them, or one that a request which
        # had got in before has created since.
        deleted = await store.delete_tenant(tenant_id)
    return DeletedTenant(sessions, len(keys))


async def delete_idle_sessions(
    store: EventStore, sandboxes: SandboxProvider, before: datetime
) -> int:
    """Delete the sessions whose log last grew before this moment, one at a time, and return
    how many."""
    deleted = 0
    while page := await store.list_idle_sessions(before, limit=_PAGE):
        for session_id in page:
            # Somebody may have come back to it since, or another process may be sweeping too.
            if await store.delete_session(session_id, idle_since=before):
                await _try_to_remove_files(store, sandboxes, session_id)
                deleted += 1
                await asyncio.sleep(_PAUSE_S)
    return deleted


async def sweep(
    store: EventStore,
    sandboxes: SandboxProvider,
    *,
    retention_days: int | None,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> None:
    """Now and then every hour, remove the files that earlier deletions have left and, unless
    `retention_days` is None, delete the sessions idle for longer than that. Runs until it is
    cancelled. Several processes may do this on one database at the same time."""
    while True:
        try:
            for session_id in await store.list_deleted_sessions():
                await _try_to_remove_files(store, sandboxes, session_id)
            if retention_days is not None:
                before = now() - timedelta(days=retention_days)
                deleted = await delete_idle_sessions(store, sandboxes, before)
                if deleted:
                    logger.info(
                        "deleted %d sessions idle for more than %d days", deleted, retention_days
                    )
        except Exception:
            logger.exception("the sweep failed; the next one tries again")
        await asyncio.sleep(_SWEEP_EVERY_S)


async def _remove_files(store: EventStore, sandboxes: SandboxProvider, session_id: str) -> None:
    await sandboxes.destroy(session_id)
    await store.forget_session(session_id)


async def _try_to_remove_files(
    store: EventStore, sandboxes: SandboxProvider, session_id: str
) -> None:
    try:
        await _remove_files(store, sandboxes, session_id)
    except Exception:
        logger.exception(
            "could not remove the files of a deleted session",
            extra={"session_id": session_id},
        )
