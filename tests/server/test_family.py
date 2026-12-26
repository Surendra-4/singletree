"""The route that lists the sessions forked from one another."""

from __future__ import annotations

from singletree.events import (
    EventData,
    MessageDelivered,
    RunCompleted,
    RunStarted,
    SessionConfig,
    SessionCreated,
    UserMessage,
)
from singletree.protocols import FamilyMember
from singletree.server.sessions import MAX_FAMILY_SESSIONS

from .harness import CountingStore, Harness, launch

FIRST_RUN: list[EventData] = [
    UserMessage(message_id="m1", text="Fix the date parser"),
    RunStarted(run_id="r1"),
    MessageDelivered(message_id="m1"),
    RunCompleted(run_id="r1", status="completed", verified=True),
]
SECOND_RUN: list[EventData] = [
    UserMessage(message_id="m2", text="And the time zones"),
    RunStarted(run_id="r2"),
    MessageDelivered(message_id="m2"),
    RunCompleted(run_id="r2", status="failed"),
]


async def fork(harness: Harness, session_id: str, at_seq: int) -> str:
    response = await harness.client.post(f"/v1/sessions/{session_id}/fork", json={"at_seq": at_seq})
    assert response.status_code == 201
    fork_id: str = response.json()["id"]
    return fork_id


async def test_a_family_is_the_root_and_its_forks_with_what_tells_them_apart() -> None:
    store = CountingStore()
    async with launch(store=store) as harness:
        parent = await store.create_session(
            harness.tenant_id, SessionConfig(), title="Dates", events=[*FIRST_RUN, *SECOND_RUN]
        )
        child = await fork(harness, parent.id, 5)
        again = "Now the time zones " + "x" * 300
        await harness.client.post(f"/v1/sessions/{child}/messages", json={"text": again})
        store.events_read = 0

        response = await harness.client.get(f"/v1/sessions/{child}/family")

        assert response.status_code == 200
        first, second = [
            (await harness.client.get(f"/v1/sessions/{session_id}")).json()
            for session_id in (parent.id, child)
        ]
        assert response.json() == {
            "root_id": parent.id,
            "truncated": False,
            "sessions": [
                {
                    "id": parent.id,
                    "parent_id": None,
                    "forked_at_seq": None,
                    "title": "Dates",
                    "created_at": first["created_at"],
                    "updated_at": first["updated_at"],
                    "status": "idle",
                    "head_seq": 9,
                    "first_message": "Fix the date parser",
                    "first_message_seq": 2,
                    "first_run": {"status": "completed", "verified": True},
                    "left_run": None,
                },
                {
                    "id": child,
                    "parent_id": parent.id,
                    "forked_at_seq": 5,
                    "title": "Dates",
                    "created_at": second["created_at"],
                    "updated_at": second["updated_at"],
                    "status": "queued",
                    "head_seq": 6,
                    "first_message": again[:200],
                    "first_message_seq": 6,
                    "first_run": None,
                    "left_run": {"status": "failed", "verified": None},
                },
            ],
        }
        assert store.events_read == 0  # no log is read for it


async def test_the_fork_of_a_deleted_session_is_a_root_without_a_parent(harness: Harness) -> None:
    """Its record still names the deleted session. In a family every `parent_id` is a session
    of the list, so that a reader can build the tree from the list alone."""
    parent = await harness.session([*FIRST_RUN, *SECOND_RUN])
    child, other = await fork(harness, parent, 5), await fork(harness, parent, 5)
    grandchild = await fork(harness, child, 5)
    assert (await harness.client.delete(f"/v1/sessions/{parent}")).status_code == 204

    family = (await harness.client.get(f"/v1/sessions/{grandchild}/family")).json()

    assert family["root_id"] == child
    assert [(s["id"], s["parent_id"], s["forked_at_seq"]) for s in family["sessions"]] == [
        (child, None, 5),
        (grandchild, child, 5),
    ]
    # What it copied from its parent is still not its own, and nobody can tell any more how
    # the parent went on.
    for session in family["sessions"]:
        assert session["first_message"] is session["first_message_seq"] is None
        assert session["first_run"] is session["left_run"] is None
    record = (await harness.client.get(f"/v1/sessions/{child}")).json()
    assert record["parent_id"] == parent
    alone = (await harness.client.get(f"/v1/sessions/{other}/family")).json()
    assert [s["id"] for s in alone["sessions"]] == [other]
    assert (await harness.client.get(f"/v1/sessions/{parent}/family")).status_code == 404


async def test_an_imported_log_that_names_another_tenants_session_learns_nothing_of_it(
    harness: Harness,
) -> None:
    """Anyone can write the log of an import, with the id of any session in it as its parent."""
    hers = await harness.session([*FIRST_RUN, *SECOND_RUN])
    stranger = await harness.other_tenant()
    own = (await stranger.post("/v1/sessions")).json()
    (created,) = await harness.store.read(own["id"])
    claims = SessionCreated(config=SessionConfig(), parent_id=hers, forked_at_seq=5)
    line = created.model_copy(update={"data": claims}).model_dump_json()

    imported = await stranger.post(
        "/v1/sessions/import", content=line, headers={"Content-Type": "application/x-ndjson"}
    )

    assert imported.status_code == 201
    family = (await stranger.get(f"/v1/sessions/{imported.json()['id']}/family")).json()
    (only,) = family["sessions"]
    assert (only["parent_id"], only["left_run"]) == (None, None)
    assert hers not in str(family)


async def test_a_large_family_is_cut_to_the_sessions_nearest_to_the_root(harness: Harness) -> None:
    root = await harness.session()

    async def forked_from(parent_id: str) -> str:
        record = await harness.store.create_session(
            harness.tenant_id, SessionConfig(), parent_id=parent_id, forked_at_seq=1
        )
        return record.id

    child = await forked_from(root)
    last = await forked_from(child)
    children = [child, *[await forked_from(root) for _ in range(MAX_FAMILY_SESSIONS - 3)]]

    full = (await harness.client.get(f"/v1/sessions/{last}/family")).json()
    children.append(await forked_from(root))
    cut = (await harness.client.get(f"/v1/sessions/{last}/family")).json()

    assert MAX_FAMILY_SESSIONS == 200
    assert full["truncated"] is False
    assert [s["id"] for s in full["sessions"]] == [root, *children[:-1], last]
    assert cut["truncated"] is True
    assert [s["id"] for s in cut["sessions"]] == [root, *children]
    assert cut["root_id"] == root


async def test_a_session_deleted_while_its_family_is_asked_for_is_404() -> None:
    class LateStore(CountingStore):
        async def list_family(
            self, tenant_id: str, session_id: str, *, limit: int
        ) -> list[FamilyMember]:
            await self.delete_session(session_id)
            return await super().list_family(tenant_id, session_id, limit=limit)

    async with launch(store=LateStore()) as harness:
        session_id = await harness.session()

        response = await harness.client.get(f"/v1/sessions/{session_id}/family")

        assert response.status_code == 404
        assert response.json() == {
            "error": {"kind": "not_found", "message": f"no session {session_id}"}
        }
