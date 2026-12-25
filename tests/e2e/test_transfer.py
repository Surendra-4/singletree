from __future__ import annotations

import asyncio

from singletree.events import (
    CancelRequested,
    Check,
    MessageDelivered,
    RunCompleted,
    ToolCompleted,
    UserMessage,
    WorkspaceSnapshotted,
)

from .stack import Client, Server, of, seq_of, tool


async def test_a_fork_has_the_log_and_the_files_of_its_fork_point_and_leaves_the_parent_alone(
    client: Client,
) -> None:
    parent = await client.create_session()
    await client.ask(parent, tool("write_file", path="f.txt", content="version 1\n"))
    before = await client.ask(parent, tool("write_file", path="f.txt", content="version 2\n"))
    fork_at = seq_of(before, of(before, RunCompleted)[0])
    first_snapshot, second_snapshot = (s.snapshot_id for s in of(before, WorkspaceSnapshotted))

    created = await client.http.post(f"/v1/sessions/{parent}/fork", json={"at_seq": fork_at})

    assert created.status_code == 201
    record = created.json()
    fork = record["id"]
    assert (record["parent_id"], record["forked_at_seq"], record["head_seq"]) == (
        parent,
        fork_at,
        fork_at,
    )
    copied = await client.log(fork)
    assert [event.data for event in copied[1:]] == [event.data for event in before[1:fork_at]]
    assert copied[0].data == before[0].data.model_copy(
        update={"parent_id": parent, "forked_at_seq": fork_at}
    )
    assert (await client.file(fork, "f.txt")).content == b"version 1\n"
    # A snapshot taken before the fork point belongs to the fork too; a later one does not.
    assert (await client.file(fork, "f.txt", snapshot=first_snapshot)).content == b"version 1\n"
    assert (await client.file(fork, "f.txt", snapshot=second_snapshot)).status_code == 404

    events = await client.ask(fork, tool("write_file", path="g.txt", content="fork\n"))

    assert of(events, RunCompleted)[-1].status == "completed"
    files = (await client.http.get(f"/v1/sessions/{fork}/files")).json()["entries"]
    assert [entry["path"] for entry in files] == ["f.txt", "g.txt"]
    new_snapshot = of(events, WorkspaceSnapshotted)[-1].snapshot_id
    diff = await client.http.get(
        f"/v1/sessions/{fork}/diff", params={"from": first_snapshot, "to": new_snapshot}
    )
    assert diff.json() == {"changes": [{"path": "g.txt", "change": "added"}]}
    assert (await client.file(fork, "g.txt", snapshot=new_snapshot)).content == b"fork\n"
    await client.replays(fork)

    assert await client.log(parent) == before
    assert (await client.file(parent, "f.txt")).content == b"version 2\n"
    assert (await client.file(parent, "g.txt")).status_code == 404


async def test_a_fork_in_the_middle_of_a_run_ends_that_run_and_takes_new_messages(
    client: Client,
) -> None:
    parent = await client.create_session()
    before = await client.ask(parent, tool("write_file", path="f.txt", content="version 1\n"))
    middle = seq_of(before, of(before, WorkspaceSnapshotted)[0])

    created = await client.http.post(f"/v1/sessions/{parent}/fork", json={"at_seq": middle})
    fork = created.json()["id"]
    (cut_short,) = of(await client.finished(fork), RunCompleted)
    events = await client.ask(fork, "!say on we go")

    answered = of(events, RunCompleted)[-1]
    assert (cut_short.status, cut_short.final_text) == ("cancelled", "")
    assert (answered.status, answered.final_text) == ("completed", "on we go")
    assert (await client.file(fork, "f.txt")).content == b"version 1\n"
    await client.replays(fork)


async def test_a_fork_at_the_result_of_a_write_has_the_written_file_and_the_record_of_it(
    client: Client,
) -> None:
    parent = await client.create_session()
    before = await client.ask(parent, tool("write_file", path="f.txt", content="version 1\n"))
    (recorded,) = of(before, WorkspaceSnapshotted)
    written = next(r for r in of(before, ToolCompleted) if r.call_id == recorded.call_id)
    result_seq, record_seq = seq_of(before, written), seq_of(before, recorded)
    assert record_seq == result_seq + 1

    created = await client.http.post(f"/v1/sessions/{parent}/fork", json={"at_seq": result_seq})

    assert created.status_code == 201
    record = created.json()
    fork = record["id"]
    assert record["forked_at_seq"] == record_seq
    copied = await client.finished(fork)
    assert [event.data for event in copied[1:record_seq]] == [
        event.data for event in before[1:record_seq]
    ]
    assert copied[record_seq].data == CancelRequested(reason="fork")
    assert (await client.file(fork, "f.txt")).content == b"version 1\n"
    assert (await client.file(fork, "f.txt", snapshot=recorded.snapshot_id)).status_code == 200
    await client.replays(fork)


async def test_an_exported_session_imports_as_an_equal_log_that_replays_and_goes_on(
    client: Client,
) -> None:
    session_id = await client.create_session()
    await client.ask(session_id, tool("write_file", path="f.txt", content="exported\n"))
    await client.ask(session_id, "!say thanks")
    exported = await client.http.get(f"/v1/sessions/{session_id}/export")
    assert exported.headers["content-type"].startswith("application/x-ndjson")

    created = await client.http.post(
        "/v1/sessions/import",
        content=exported.content,
        headers={"Content-Type": exported.headers["content-type"]},
    )

    assert created.status_code == 201
    imported = created.json()["id"]
    assert imported != session_id
    original, copy = await client.log(session_id), await client.log(imported)
    assert [event.data for event in copy] == [event.data for event in original]
    assert [event.seq for event in copy] == [event.seq for event in original]
    await client.replays(imported)

    events = await client.ask(imported, "!say hello again")
    assert of(events, RunCompleted)[-1].final_text == "hello again"
    await client.replays(imported)


async def test_an_import_runs_nothing_until_its_owner_posts_a_message(
    client: Client, server: Server
) -> None:
    """An exported log is text, and anyone can write one: here it holds a message that no run
    picked up, with a completion check, which is a shell command. Importing it must not run
    that command. The owner's next message does start the work the log holds."""
    (created,) = await client.log(await client.create_session())
    left_behind = UserMessage(
        message_id="m1",
        text="!say first",
        checks=(Check(name="proof", command="touch proof.txt"),),
    )
    lines = [created, created.model_copy(update={"seq": 2, "data": left_behind})]

    answer = await client.http.post(
        "/v1/sessions/import",
        content="".join(event.model_dump_json() + "\n" for event in lines),
        headers={"Content-Type": "application/x-ndjson"},
    )

    assert answer.status_code == 201, answer.text
    imported = answer.json()["id"]
    proof = server.workspace(imported) / "proof.txt"
    for _ in range(10):  # long enough for an idle worker to have started on it
        await asyncio.sleep(0.05)
        assert await client.status(imported) == "idle"
        assert not proof.exists()
    assert len(await client.log(imported)) == 2

    events = await client.ask(imported, "!say second")

    assert [delivered.message_id for delivered in of(events, MessageDelivered)][:1] == ["m1"]
    assert len(of(events, MessageDelivered)) == 2
    (completed,) = of(events, RunCompleted)
    assert (completed.status, completed.verified) == ("completed", True)
    assert proof.exists()
