"""A tenant's own notes: list them, add one, delete one or all of them.

Listing and deleting work also where memory is off: notes made while it was on stay their
tenant's to see and to remove.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query, Response

from singletree.notes import note_text
from singletree.protocols import Note
from singletree.server.errors import ApiError, invalid, not_found, retry_after
from singletree.server.schemas import AddMemory, MemoryList
from singletree.server.state import API_PREFIX, Auth, State

router = APIRouter(prefix=API_PREFIX)

# A tenant at its limit gets room when it deletes a note, which no clock predicts.
_NOTE_CAP_RETRY_S = 60.0


@router.get("/memories")
async def list_memories(
    state: State,
    who: Auth,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    before: str | None = None,
) -> MemoryList:
    page = await state.runtime.store.list_notes(who.tenant_id, limit=limit + 1, before=before)
    notes = page[:limit]
    return MemoryList(
        memories=tuple(notes), next_before=notes[-1].id if len(page) > limit else None
    )


@router.post("/memories", status_code=201)
async def add_memory(body: AddMemory, state: State, who: Auth, response: Response) -> Note:
    """201 with the new note, or 200 with the note that has this text already."""
    config = state.runtime.config.memory
    if not config.enabled:
        raise ApiError(409, "memory_off", "memory is off on this server, so it takes no notes")
    text = note_text(body.text)
    if not text:
        raise invalid("text: the note is empty")
    if len(text) > config.max_note_chars:
        raise ApiError(
            413,
            "note_too_large",
            f"the note has {len(text)} characters; the limit is {config.max_note_chars}",
        )
    added = await state.runtime.store.add_note(
        who.tenant_id, text, written_by="user", limit=config.max_notes_per_tenant
    )
    if added is None:
        raise ApiError(
            429,
            "too_many_notes",
            f"this tenant already keeps {config.max_notes_per_tenant} notes; delete one to make "
            "room",
            headers=retry_after(_NOTE_CAP_RETRY_S),
        )
    note, created = added
    if not created:
        response.status_code = 200
    return note


@router.delete("/memories/{note_id}", status_code=204)
async def delete_memory(note_id: str, state: State, who: Auth) -> None:
    if not await state.runtime.store.delete_note(who.tenant_id, note_id):
        raise not_found(f"note {note_id}")


@router.delete("/memories", status_code=204)
async def delete_memories(state: State, who: Auth) -> None:
    await state.runtime.store.delete_notes(who.tenant_id)
