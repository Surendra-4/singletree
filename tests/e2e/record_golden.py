"""Records the sessions in `tests/replay/golden/`. When to run it, and how, is said there.

Each function plays one session on a real server with the scripted model and returns its log as
the server exports it.
"""

from __future__ import annotations

import asyncio
import sys
import tempfile
from collections.abc import Awaitable, Callable
from pathlib import Path

from singletree.events import ApprovalRequested, Event, RunCompleted, WorkspaceSnapshotted

from .stack import Client, config_for, seq_of, serving, tool

GOLDEN = Path(__file__).parents[1] / "replay" / "golden"
WRITE = tool("write_file", path="answer.txt", content="42\n")


async def plain_answer(client: Client) -> str:
    """A question and its answer, in the native protocol."""
    session_id = await client.create_session(features={"protocol": "native"})
    await client.ask(session_id, "Hello! What can you do?")
    return session_id


async def approval_and_checks(client: Client) -> str:
    """A write that is allowed and passes its check, then a command that is denied and a check
    that sends the model back to work until its rounds are used up."""
    session_id = await client.create_session(permission_mode="ask")
    await answer_approval(
        client,
        session_id,
        WRITE,
        {"decision": "allow"},
        {"name": "answer", "command": "grep -q 42 answer.txt"},
    )
    await answer_approval(
        client,
        session_id,
        tool("run", command="rm answer.txt"),
        {"decision": "deny", "note": "Keep the file."},
        {"name": "removed", "command": "test ! -e answer.txt"},
    )
    return session_id


async def fork(client: Client) -> str:
    """A fork from the middle of a run, which has to be closed first, that goes its own way."""
    parent_id = await client.create_session()
    events = await client.ask(parent_id, WRITE)
    snapshot = next(e.data for e in events if isinstance(e.data, WorkspaceSnapshotted))
    response = await client.http.post(
        f"/v1/sessions/{parent_id}/fork", json={"at_seq": seq_of(events, snapshot)}
    )
    assert response.status_code == 201, response.text
    session_id: str = response.json()["id"]
    await client.finished(session_id)
    await client.ask(session_id, tool("read_file", path="answer.txt"))
    return session_id


async def answer_approval(
    client: Client,
    session_id: str,
    text: str,
    answer: dict[str, str],
    check: dict[str, str],
) -> None:
    """Send a message whose one tool call needs an approval, give the answer to it, and wait
    for the end of the run."""
    seen = await client.log(session_id)
    await client.say(session_id, text, checks=[check])
    async with client.stream(session_id, last_event_id=seen[-1].seq) as stream:
        asked = await stream.until(ApprovalRequested)
        response = await client.http.post(
            f"/v1/sessions/{session_id}/approvals", json={"call_id": asked.call_id, **answer}
        )
        assert response.status_code == 202, response.text
        await stream.until(RunCompleted)


SESSIONS: dict[str, Callable[[Client], Awaitable[str]]] = {
    "plain-answer": plain_answer,
    "approval-and-checks": approval_and_checks,
    "fork": fork,
}


async def record(names: list[str]) -> None:
    with tempfile.TemporaryDirectory() as directory:
        async with (
            serving(config_for(Path(directory))) as server,
            Client(server.url) as client,
        ):
            for name in names:
                events = await client.replays(await SESSIONS[name](client))
                await asyncio.to_thread(write, GOLDEN / f"{name}.jsonl", events)


def as_lines(events: list[Event]) -> str:
    """The log as `singletree export` writes it."""
    return "".join(event.model_dump_json() + "\n" for event in events)


def write(file: Path, events: list[Event]) -> None:
    file.write_text(as_lines(events))
    print(f"{file}: {len(events)} events")


if __name__ == "__main__":
    asyncio.run(record(sys.argv[1:] or list(SESSIONS)))
