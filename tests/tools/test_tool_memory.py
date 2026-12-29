"""The memory tools: what a model reads when it saves, searches and deletes notes."""

from __future__ import annotations

from dataclasses import replace

import pytest

from singletree.config import MemoryConfig
from singletree.events import Features, Ref, SessionConfig
from singletree.protocols import ToolContext, ToolOutput
from singletree.store.memory import MemoryStore
from singletree.tools import builtin_registry
from singletree.tools.base import BuiltinRegistry
from singletree.tools.memory import add_memory_tools

NAMES = ["remember", "recall", "forget"]


class Memory:
    """The memory tools of one tenant's session on a store of their own."""

    def __init__(
        self, store: MemoryStore, tools: BuiltinRegistry, ctx: ToolContext, tenant_id: str
    ) -> None:
        self.store, self.tools, self.tenant_id = store, tools, tenant_id
        self.ctx = replace(ctx, tenant_id=tenant_id)

    async def __call__(self, name: str, **args: str) -> ToolOutput:
        tool = self.tools.get(name)
        assert tool is not None
        return await tool.run(args, self.ctx)


@pytest.fixture
async def memory(ctx: ToolContext) -> Memory:
    store = MemoryStore()
    tenant = await store.create_tenant("t")
    tools = builtin_registry()
    add_memory_tools(tools, store, MemoryConfig(max_notes_per_tenant=2, max_note_chars=30))
    return Memory(store, tools, ctx, tenant.id)


def test_the_memory_tools_are_offered_only_to_the_sessions_that_ask() -> None:
    tools = builtin_registry()
    add_memory_tools(tools, MemoryStore(), MemoryConfig())
    asking = SessionConfig(features=Features(memory=True))

    assert not set(NAMES) & {spec.name for spec in tools.specs(asking)}
    assert tools.added(SessionConfig()) == []
    assert [spec.name for spec in tools.added(asking)] == NAMES


def test_saving_and_deleting_are_changes_and_searching_is_not(memory: Memory) -> None:
    specs = {name: memory.tools.get(name).spec for name in NAMES}

    assert [specs[name].mutating for name in NAMES] == [True, False, True]
    assert specs["forget"].ref_params == {"id": "note"}
    assert all(len(spec.description) <= 160 for spec in specs.values())


async def test_a_saved_note_is_named_and_may_be_referred_to(memory: Memory) -> None:
    saved = await memory("remember", text="  Indent\nwith tabs. ")

    (note,) = await memory.store.list_notes(memory.tenant_id)
    assert (note.text, note.written_by, note.session_id) == ("Indent with tabs.", "model", "ses_1")
    assert (saved.ok, saved.output) == (True, f"Saved as note {note.id}.")
    assert saved.refs == (Ref(kind="note", value=note.id),)


async def test_the_same_note_again_is_said_to_be_saved_already(memory: Memory) -> None:
    await memory("remember", text="tabs")

    again = await memory("remember", text="tabs ")

    (note,) = await memory.store.list_notes(memory.tenant_id)
    assert (again.ok, again.output) == (True, f"This is already saved, as note {note.id}.")
    assert again.refs == (Ref(kind="note", value=note.id),)


@pytest.mark.parametrize(
    ("text", "says"),
    [
        ("x" * 31, "The note has 31 characters and the limit is 30. Say it in fewer words."),
        (" \n ", "The note is empty. Write the fact to keep."),
    ],
    ids=["too long", "empty"],
)
async def test_a_note_that_cannot_be_kept_is_refused(memory: Memory, text: str, says: str) -> None:
    refused = await memory("remember", text=text)

    assert (refused.ok, refused.output) == (False, says)
    assert await memory.store.list_notes(memory.tenant_id) == []


async def test_at_the_limit_a_note_has_to_be_forgotten_first(memory: Memory) -> None:
    await memory("remember", text="one")
    await memory("remember", text="two")

    refused = await memory("remember", text="three")

    assert not refused.ok
    assert refused.output == "The limit of 2 saved notes is reached. Forget one first."


async def test_a_search_gives_each_note_with_its_id(memory: Memory) -> None:
    await memory("remember", text="The tests use pytest.")
    note = (await memory.store.list_notes(memory.tenant_id))[0]

    found = await memory("recall", query="which TESTS")
    missed = await memory("recall", query="zebra")

    assert (found.ok, found.output) == (True, f"- {note.id}: The tests use pytest.")
    assert found.refs == (Ref(kind="note", value=note.id),)
    assert (missed.ok, missed.output, missed.refs) == (
        True,
        "No saved note shares a word with the query.",
        (),
    )


async def test_a_forgotten_note_is_gone(memory: Memory) -> None:
    await memory("remember", text="tabs")
    (note,) = await memory.store.list_notes(memory.tenant_id)

    forgotten = await memory("forget", id=note.id)
    again = await memory("forget", id=note.id)

    assert (forgotten.ok, forgotten.output) == (True, f"Forgot note {note.id}.")
    assert not again.ok
    assert again.output == f"There is no saved note {note.id}. Find the id with recall."
    assert await memory.store.list_notes(memory.tenant_id) == []


async def test_a_session_forgets_no_note_of_another_tenant(memory: Memory) -> None:
    other = await memory.store.create_tenant("other")
    added = await memory.store.add_note(other.id, "theirs", written_by="user", limit=9)
    assert added is not None

    refused = await memory("forget", id=added[0].id)

    assert not refused.ok
    assert await memory.store.list_notes(other.id) == [added[0]]
