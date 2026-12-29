"""Notes kept across sessions, on a real server: saved in one, shown to the next, and forgotten."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from singletree.config import MemoryConfig
from singletree.events import (
    MemoryShown,
    ModelRequested,
    ShownNote,
    ToolCompleted,
    WorkspaceSnapshotted,
)

from .stack import Client, config_for, of, serving, tool

FACT = "The tests are run with make check."
ASKING = {"memory": True}


@pytest.fixture
async def client(tmp_path: Path) -> AsyncIterator[Client]:
    async with (
        serving(config_for(tmp_path, memory=MemoryConfig(enabled=True))) as server,
        Client(server.url) as caller,
    ):
        yield caller


async def notes(client: Client) -> list[dict[str, str]]:
    found: list[dict[str, str]] = (await client.http.get("/v1/memories")).json()["memories"]
    return found


async def test_a_note_saved_in_one_session_is_shown_to_the_next_and_forgotten_there(
    client: Client,
) -> None:
    first = await client.create_session(features=ASKING)
    events = await client.ask(first, tool("remember", text=FACT))
    (note,) = await notes(client)
    assert (note["text"], note["written_by"], note["session_id"]) == (FACT, "model", first)
    assert of(events, ToolCompleted)[-1].output == f"Saved as note {note['id']}."
    assert not of(events, MemoryShown)  # there was no note yet
    assert not of(events, WorkspaceSnapshotted)

    second = await client.create_session(features=ASKING)
    events = await client.ask(second, tool("recall", query="how are the tests run"))
    assert of(events, MemoryShown) == [MemoryShown(notes=(ShownNote(id=note["id"], text=FACT),))]
    assert of(events, ToolCompleted)[-1].output == f"- {note['id']}: {FACT}"
    # The notes are part of the session's own messages: the system prompt, whose tokens the
    # sessions of a model server share, is the same with them as without.
    one, other = [of(await client.log(each), ModelRequested)[0] for each in (first, second)]
    assert one.system_digest == other.system_digest

    events = await client.ask(second, tool("forget", id=note["id"]))
    assert of(events, ToolCompleted)[-1].output == f"Forgot note {note['id']}."
    assert await notes(client) == []
    await client.replays(first)
    await client.replays(second)


async def test_a_deleted_note_stays_in_the_log_of_a_session_that_was_shown_it(
    client: Client,
) -> None:
    other = "Deploys run on Friday."
    added = {}
    for text in (other, FACT):
        added[text] = (await client.http.post("/v1/memories", json={"text": text})).json()["id"]
    first = await client.create_session(features=ASKING)
    await client.ask(first, "!say hello")

    deleted = await client.http.delete(f"/v1/memories/{added[FACT]}")
    second = await client.create_session(features=ASKING)
    events = await client.ask(second, "!say hello")

    assert deleted.status_code == 204
    (before,) = of(await client.log(first), MemoryShown)
    assert {note.text for note in before.notes} == {FACT, other}
    (after,) = of(events, MemoryShown)
    assert [note.text for note in after.notes] == [other]


async def test_a_session_forgets_only_a_note_it_has_been_shown(client: Client) -> None:
    session_id = await client.create_session(features=ASKING)

    events = await client.ask(session_id, tool("forget", id="note_guessed"))

    error = of(events, ToolCompleted)[-1].error
    assert error is not None
    assert (error.kind, error.message) == (
        "unknown_reference",
        'There is no note "note_guessed". No note is known yet; find it with recall first.',
    )


async def test_a_read_only_session_saves_no_note(client: Client) -> None:
    session_id = await client.create_session(features=ASKING, permission_mode="readonly")

    events = await client.ask(session_id, tool("remember", text=FACT))

    error = of(events, ToolCompleted)[-1].error
    assert error is not None
    assert error.message == "This session is read-only, so remember is not allowed."
    assert await notes(client) == []
