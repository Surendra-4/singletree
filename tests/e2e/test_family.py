from __future__ import annotations

from pathlib import Path

from singletree.events import RunCompleted, SessionConfig, WorkspaceSnapshotted

from .stack import Client, config_for, of, seq_of, serving, tool

PASSES = [{"name": "proof", "command": "true"}]
FAILS = [{"name": "proof", "command": "false"}]


async def fork(client: Client, session_id: str, at_seq: int) -> str:
    created = await client.http.post(f"/v1/sessions/{session_id}/fork", json={"at_seq": at_seq})
    assert created.status_code == 201, created.text
    fork_id: str = created.json()["id"]
    return fork_id


async def test_a_family_shows_every_attempt_from_the_root_down_and_how_each_went(
    tmp_path: Path,
) -> None:
    async with (
        serving(config_for(tmp_path, auth="api_key")) as server,
        Client(server.url, await server.key("alice")) as alice,
        Client(server.url, await server.key("bob")) as bob,
    ):

        async def family(session_id: str) -> dict[str, object]:
            answer = await alice.http.get(f"/v1/sessions/{session_id}/family")
            assert answer.status_code == 200, answer.text
            found: dict[str, object] = answer.json()
            return found

        async def told(session_id: str) -> list[tuple[object, ...]]:
            listed = (await family(session_id))["sessions"]
            assert isinstance(listed, list)
            return [
                (
                    s["id"],
                    s["parent_id"],
                    s["forked_at_seq"],
                    s["first_message"],
                    s["first_message_seq"],
                    s["first_run"],
                    s["left_run"],
                )
                for s in listed
            ]

        root = await alice.create_session()
        write = tool("write_file", path="f.txt", content="1\n")
        first_run = await alice.ask(root, write, checks=PASSES)
        at = seq_of(first_run, of(first_run, RunCompleted)[0])
        await alice.ask(root, "!say the first attempt")
        # Two more attempts at the second message, and one at the message of the second of them.
        second = await fork(alice, root, at)
        third = await fork(alice, root, at)
        assert (await family(second))["root_id"] == root
        await alice.ask(second, "!say the second attempt", checks=PASSES)
        events = await alice.ask(third, "!say the third attempt", checks=FAILS)
        of_third = await fork(alice, third, seq_of(events, of(events, RunCompleted)[-1]))
        # The first run did better than the last one of the same session.
        await alice.ask(second, "!say one more thing", checks=FAILS)

        unverified = {"status": "completed", "verified": None}
        verified = {"status": "completed", "verified": True}
        failed = {"status": "completed", "verified": False}
        expected = [
            (root, None, None, write, 2, verified, None),
            (second, root, at, "!say the second attempt", at + 1, verified, unverified),
            (third, root, at, "!say the third attempt", at + 1, failed, unverified),
            (of_third, third, len(events), None, None, None, None),
        ]
        for session_id in (root, second, third, of_third):
            assert await told(session_id) == expected
            assert (await bob.http.get(f"/v1/sessions/{session_id}/family")).status_code == 404

        # Without the session it was forked from, an attempt starts a family of its own.
        assert (await alice.http.delete(f"/v1/sessions/{third}")).status_code == 204
        assert await told(root) == expected[:2]
        assert await told(of_third) == [(of_third, None, len(events), None, None, None, None)]
        assert (await alice.http.get(f"/v1/sessions/{third}/family")).status_code == 404

        record = (await alice.http.get(f"/v1/sessions/{root}")).json()
        for _ in range(199):
            await server.runtime.store.create_session(
                record["tenant_id"], SessionConfig(), parent_id=second, forked_at_seq=1
            )
        assert (await family(root))["truncated"] is True
        nearest = await told(root)
        assert nearest[:2] == expected[:2]
        assert [row[1:3] for row in nearest[2:]] == [(second, 1)] * 198


async def test_a_message_to_a_fork_that_cut_a_run_short_is_answered_by_its_own_run(
    client: Client,
) -> None:
    """Whether the message or the end of the copied run comes first in the log is up to the
    worker. The answer is the same."""
    root = await client.create_session()
    write = tool("write_file", path="f.txt", content="1\n")
    log = await client.ask(root, write, checks=PASSES)
    middle = seq_of(log, of(log, WorkspaceSnapshotted)[0])
    await client.ask(root, "!say on we go")
    cut = await fork(client, root, middle)

    await client.say(cut, "!say after all", checks=FAILS)
    closed, answer = of(await client.finished(cut, runs=2), RunCompleted)

    assert (closed.status, answer.status) == ("cancelled", "completed")
    listed = (await client.http.get(f"/v1/sessions/{cut}/family")).json()["sessions"]
    (found,) = [s for s in listed if s["id"] == cut]
    assert found["first_message"] == "!say after all"
    assert found["first_run"] == {"status": "completed", "verified": False}
    assert found["left_run"] == {"status": "completed", "verified": None}
