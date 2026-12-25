from __future__ import annotations

import httpx

from singletree.events import (
    ApprovalRequested,
    ApprovalResolved,
    RunCompleted,
    ToolCompleted,
    ToolRequested,
    ToolStarted,
)

from .stack import Client, EventStream, eventually, of, tool

WRITE = tool("write_file", path="a.txt", content="A\n")


async def asked_to_write(client: Client, stream: EventStream, session_id: str) -> ApprovalRequested:
    """Have the model propose a write in a session that asks first; return the question."""
    await client.say(session_id, WRITE)
    return await stream.until(ApprovalRequested)


async def resolve(client: Client, session_id: str, call_id: str, **decision: str) -> httpx.Response:
    return await client.http.post(
        f"/v1/sessions/{session_id}/approvals", json={"call_id": call_id, **decision}
    )


async def test_a_call_that_needs_approval_waits_and_runs_once_it_is_allowed(
    client: Client,
) -> None:
    session_id = await client.create_session(permission_mode="ask")
    async with client.stream(session_id) as stream:
        asked = await asked_to_write(client, stream, session_id)
        assert asked.summary.startswith("write_file(")
        assert await eventually(lambda: client.status(session_id), lambda s: s == "waiting")
        assert (await client.file(session_id, "a.txt")).status_code == 404

        accepted = await resolve(client, session_id, asked.call_id, decision="allow")
        assert accepted.status_code == 202
        await stream.until(RunCompleted)

    (requested,) = [r for r in of(stream.events, ToolRequested) if r.origin == "model"]
    assert (requested.call.call_id, requested.decision, requested.rule) == (
        asked.call_id,
        "ask",
        "ask",
    )
    assert of(stream.events, ToolCompleted)[-1].ok
    assert (await client.file(session_id, "a.txt")).content == b"A\n"
    await client.replays(session_id)


async def test_a_denied_call_fails_and_the_model_is_told_why(client: Client) -> None:
    session_id = await client.create_session(permission_mode="ask")
    async with client.stream(session_id) as stream:
        asked = await asked_to_write(client, stream, session_id)
        await resolve(client, session_id, asked.call_id, decision="deny", note="not now")
        completed = await stream.until(RunCompleted)

    result = of(stream.events, ToolCompleted)[-1]
    assert (result.call_id, result.ok) == (asked.call_id, False)
    assert result.error is not None
    assert result.error.kind == "denied"
    assert asked.call_id not in [started.call_id for started in of(stream.events, ToolStarted)]
    told = "The user did not allow this call. They said: not now"
    assert completed.final_text == f"Done. The tool returned: {told}"
    assert (await client.file(session_id, "a.txt")).status_code == 404
    await client.replays(session_id)


async def test_approval_for_the_session_lets_the_next_call_of_that_tool_run_unasked(
    client: Client,
) -> None:
    session_id = await client.create_session(permission_mode="ask")
    async with client.stream(session_id) as stream:
        asked = await asked_to_write(client, stream, session_id)
        await resolve(client, session_id, asked.call_id, decision="allow", scope="session")
        await stream.until(RunCompleted)

    events = await client.ask(session_id, tool("write_file", path="b.txt", content="B\n"))

    assert len(of(events, ApprovalRequested)) == 1
    again = of(events, ToolRequested)[-1]
    assert (again.decision, again.rule) == ("allow", "session_grant")
    assert (await client.file(session_id, "b.txt")).content == b"B\n"
    await client.replays(session_id)


async def test_a_pending_approval_is_shown_again_to_a_reader_that_reconnects(
    client: Client,
) -> None:
    session_id = await client.create_session(permission_mode="ask")
    async with client.stream(session_id) as stream:
        asked = await asked_to_write(client, stream, session_id)

    async with client.stream(session_id) as reloaded:  # a browser tab that was reloaded
        assert await reloaded.until(ApprovalRequested) == asked
        assert not of(reloaded.events, ApprovalResolved)
        assert not of(await client.log(session_id), ApprovalResolved)
        await resolve(client, session_id, asked.call_id, decision="allow")
        await reloaded.until(RunCompleted)

    late = await resolve(client, session_id, asked.call_id, decision="allow")
    assert late.status_code == 409
    assert late.json()["error"]["kind"] == "not_pending"
