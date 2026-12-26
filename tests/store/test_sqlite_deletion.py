"""Deleting from SQLite is for good: the text must not stay in the file."""

from __future__ import annotations

from pathlib import Path

from singletree.events import EventData, SessionConfig, ToolCompleted, UserMessage
from singletree.store.sqlite import SqliteStore

from .conftest import add_tenants

MARK = "only-in-the-deleted-session"


async def test_a_deleted_session_cannot_be_read_from_the_file(tmp_path: Path) -> None:
    """Of a log of many pages, which go back to the file as free ones, and of a short one, which
    shares its page with what is kept."""
    path = tmp_path / "singletree.db"
    long: list[EventData] = [
        ToolCompleted(call_id=f"c{n}", ok=True, output=f"{MARK} " * 40) for n in range(300)
    ]
    store = await SqliteStore.open(path)
    try:
        await store.migrate()
        await add_tenants(store, "tenant_1")
        kept = await store.create_session(
            "tenant_1", SessionConfig(), events=[UserMessage(message_id="m", text="stays")]
        )
        for events in (long, [UserMessage(message_id="m", text=MARK)]):
            doomed = await store.create_session(
                "tenant_1", SessionConfig(), title=MARK, events=events
            )
            await store.append(doomed.id, [UserMessage(message_id="n", text=MARK)])
            await store.delete_session(doomed.id)
        assert await store.get_session(kept.id) == kept
    finally:
        await store.close()  # the last connection writes the log file into the database

    ((name, content),) = files_in(tmp_path).items()
    assert name == path.name
    assert b"stays" in content
    assert MARK.encode() not in content


def files_in(directory: Path) -> dict[str, bytes]:
    return {file.name: file.read_bytes() for file in directory.iterdir()}
