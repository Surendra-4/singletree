"""The memory tools: save a note for later sessions, search the saved ones, delete one.

They work on the store and not in the workspace. A server that keeps notes adds them to its
registry, and they are offered to the sessions that ask for memory.
"""

from __future__ import annotations

from collections.abc import Sequence

from pydantic import JsonValue

from singletree.config import MemoryConfig
from singletree.events import Ref
from singletree.notes import note_line, note_text, ranked
from singletree.protocols import EventStore, Tool, ToolContext, ToolOutput, ToolSpec
from singletree.tools.base import Args, BuiltinRegistry, BuiltinTool, ToolFailure


class RememberArgs(Args):
    text: str


class RecallArgs(Args):
    query: str


class ForgetArgs(Args):
    id: str


def _one_string(name: str, description: str) -> dict[str, JsonValue]:
    """The parameters of a tool that takes one string."""
    return {
        "type": "object",
        "properties": {name: {"type": "string", "description": description}},
        "required": [name],
        "additionalProperties": False,
    }


_REMEMBER = ToolSpec(
    name="remember",
    description=(
        "Save a short note for later sessions to read: a lasting fact or preference, not a step "
        "of the current task."
    ),
    parameters=_one_string("text", "The fact to keep, in one or two sentences."),
    mutating=True,
)
_RECALL = ToolSpec(
    name="recall",
    description=(
        "Search the notes saved by earlier sessions. Returns up to 5 that share words with the "
        "query, each with its id."
    ),
    parameters=_one_string("query", "Words to look for."),
)
_FORGET = ToolSpec(
    name="forget",
    description="Delete a saved note by its id, when it is wrong or no longer true.",
    parameters=_one_string("id", "The id of the note, as you were shown it."),
    mutating=True,
    ref_params={"id": "note"},
)


def add_memory_tools(registry: BuiltinRegistry, store: EventStore, config: MemoryConfig) -> None:
    """Add `remember`, `recall` and `forget`, for the sessions that ask for memory."""

    async def remember(args: RememberArgs, ctx: ToolContext) -> ToolOutput:
        text = note_text(args.text)
        if not text:
            raise ToolFailure("invalid_arguments", "The note is empty. Write the fact to keep.")
        if len(text) > config.max_note_chars:
            raise ToolFailure(
                "note_too_long",
                f"The note has {len(text)} characters and the limit is "
                f"{config.max_note_chars}. Say it in fewer words.",
            )
        added = await store.add_note(
            ctx.tenant_id,
            text,
            written_by="model",
            session_id=ctx.session_id,
            limit=config.max_notes_per_tenant,
        )
        if added is None:
            raise ToolFailure(
                "memory_full",
                f"The limit of {config.max_notes_per_tenant} saved notes is reached. Forget one "
                "first.",
            )
        note, created = added
        if created:
            return _showing(f"Saved as note {note.id}.", [note.id])
        return _showing(f"This is already saved, as note {note.id}.", [note.id])

    async def recall(args: RecallArgs, ctx: ToolContext) -> ToolOutput:
        found = ranked(await store.list_notes(ctx.tenant_id), args.query)
        if not found:
            return ToolOutput(ok=True, output="No saved note shares a word with the query.")
        lines = [note_line(note.id, note.text) for note in found]
        return _showing("\n".join(lines), [note.id for note in found])

    async def forget(args: ForgetArgs, ctx: ToolContext) -> ToolOutput:
        if not await store.delete_note(ctx.tenant_id, args.id):
            raise ToolFailure(
                "not_found", f"There is no saved note {args.id}. Find the id with recall."
            )
        return ToolOutput(ok=True, output=f"Forgot note {args.id}.")

    tools: list[Tool] = [
        BuiltinTool(_REMEMBER, RememberArgs, remember),
        BuiltinTool(_RECALL, RecallArgs, recall),
        BuiltinTool(_FORGET, ForgetArgs, forget),
    ]
    registry.add(tools, lambda session: session.features.memory)


def _showing(output: str, note_ids: Sequence[str]) -> ToolOutput:
    """A result that shows the model these notes, whose ids it may then name."""
    refs = tuple(Ref(kind="note", value=note_id) for note_id in note_ids)
    return ToolOutput(ok=True, output=output, refs=refs)
