"""The routes for a tenant's own notes, and what a server says about memory."""

from __future__ import annotations

import itertools
from collections.abc import AsyncIterator

import pytest

from singletree.config import MemoryConfig

from .harness import Harness, api_config, launch
from .idp import CLIENT_SECRET, IdentityProvider
from .test_signin import ELSEWHERE, OWN, SECRET_ENV, browser, serving, sign_in

ON = MemoryConfig(enabled=True, max_notes_per_tenant=3, max_note_chars=20)


@pytest.fixture(autouse=True)
def ids_in_order(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ids of one millisecond sort by chance. Counted ones sort as they were made."""
    count = itertools.count(1)
    monkeypatch.setattr(
        "singletree.store.memory.new_id", lambda prefix: f"{prefix}_{next(count):04}"
    )


@pytest.fixture
async def on() -> AsyncIterator[Harness]:
    async with launch(config=api_config(memory=ON)) as running:
        yield running


async def add(harness: Harness, text: str) -> str:
    response = await harness.client.post("/v1/memories", json={"text": text})
    assert response.status_code == 201, response.text
    note_id: str = response.json()["id"]
    return note_id


async def listed(harness: Harness) -> list[str]:
    return [note["text"] for note in (await harness.client.get("/v1/memories")).json()["memories"]]


async def test_a_note_the_user_adds_is_theirs_and_on_one_line(on: Harness) -> None:
    response = await on.client.post("/v1/memories", json={"text": " tabs,\n not spaces "})

    assert response.status_code == 201
    note = response.json()
    assert note == {
        "id": note["id"],
        "tenant_id": on.tenant_id,
        "text": "tabs, not spaces",
        "created_at": note["created_at"],
        "written_by": "user",
        "session_id": None,
    }
    again = await on.client.post("/v1/memories", json={"text": "tabs, not spaces"})
    assert (again.status_code, again.json()) == (200, note)


async def test_notes_are_listed_newest_first_a_page_at_a_time(on: Harness) -> None:
    for text in ("one", "two", "three"):
        await add(on, text)

    first = (await on.client.get("/v1/memories", params={"limit": 2})).json()
    rest = (
        await on.client.get("/v1/memories", params={"limit": 2, "before": first["next_before"]})
    ).json()

    assert [note["text"] for note in first["memories"]] == ["three", "two"]
    assert first["next_before"] == first["memories"][-1]["id"]
    assert ([note["text"] for note in rest["memories"]], rest["next_before"]) == (["one"], None)


@pytest.mark.parametrize(
    ("body", "status", "kind"),
    [
        (b'{"text": "xxxxxxxxxxxxxxxxxxxxx"}', 413, "note_too_large"),
        (b'{"text": " \\n "}', 422, "invalid_request"),
        (b'{"text": ""}', 422, "invalid_request"),
        (b'{"text": "\\ud800"}', 422, "invalid_request"),
        (b'{"text": "x", "written_by": "model"}', 422, "invalid_request"),
    ],
    ids=["too long", "blank", "empty", "not unicode", "unknown field"],
)
async def test_a_note_that_cannot_be_kept_is_refused(
    on: Harness, body: bytes, status: int, kind: str
) -> None:
    response = await on.client.post(
        "/v1/memories", content=body, headers={"Content-Type": "application/json"}
    )

    assert (response.status_code, response.json()["error"]["kind"]) == (status, kind)
    assert await listed(on) == []


async def test_at_the_limit_one_note_has_to_be_deleted_first(on: Harness) -> None:
    for text in ("one", "two", "three"):
        await add(on, text)

    response = await on.client.post("/v1/memories", json={"text": "four"})

    assert response.status_code == 429
    assert response.json()["error"] == {
        "kind": "too_many_notes",
        "message": "this tenant already keeps 3 notes; delete one to make room",
    }
    assert "retry-after" not in response.headers  # waiting makes no room


async def test_a_tenant_deletes_its_own_notes_and_no_other(on: Harness) -> None:
    mine = await add(on, "mine")
    await add(on, "also mine")
    stranger = await on.other_tenant()
    theirs = (await stranger.post("/v1/memories", json={"text": "theirs"})).json()["id"]

    refused = await on.client.delete(f"/v1/memories/{theirs}")
    one = await on.client.delete(f"/v1/memories/{mine}")
    again = await on.client.delete(f"/v1/memories/{mine}")

    assert (refused.status_code, refused.json()["error"]["kind"]) == (404, "not_found")
    assert (one.status_code, again.status_code) == (204, 404)
    assert await listed(on) == ["also mine"]
    assert (await on.client.delete("/v1/memories")).status_code == 204
    assert await listed(on) == []
    assert [n["text"] for n in (await stranger.get("/v1/memories")).json()["memories"]] == [
        "theirs"
    ]


async def test_a_person_signed_in_by_cookie_reads_and_deletes_their_own_notes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(SECRET_ENV, CLIENT_SECRET)
    idp = IdentityProvider()
    async with serving(idp) as harness:
        person = browser(harness)
        await sign_in(person, idp)
        tenant_id = (await person.get("/v1/auth/me")).json()["tenant_id"]
        for text in ("one", "two"):
            await harness.store.add_note(tenant_id, text, written_by="model", limit=3)
        await harness.store.add_note(harness.tenant_id, "not hers", written_by="user", limit=3)
        read = (await person.get("/v1/memories")).json()["memories"]
        one = f"/v1/memories/{read[0]['id']}"

        elsewhere = {"Origin": ELSEWHERE}
        refused = [
            await person.post("/v1/memories", json={"text": "planted"}, headers=elsewhere),
            await person.delete(one, headers=elsewhere),
            await person.delete("/v1/memories", headers=elsewhere),
        ]
        kept = len(await harness.store.list_notes(tenant_id))
        deleted = await person.delete(one, headers=OWN)
        left = (await person.get("/v1/memories")).json()["memories"]
        cleared = await person.delete("/v1/memories", headers=OWN)

        answers = [(r.status_code, r.json()["error"]["kind"]) for r in refused]
        assert [note["text"] for note in read] == ["two", "one"]
        assert answers == [(403, "signin_cross_origin")] * 3
        assert kept == 2
        assert (deleted.status_code, [note["text"] for note in left]) == (204, ["one"])
        assert (cleared.status_code, await harness.store.list_notes(tenant_id)) == (204, [])
        assert [n.text for n in await harness.store.list_notes(harness.tenant_id)] == ["not hers"]


async def test_deleting_a_session_keeps_the_notes_saved_in_it(on: Harness) -> None:
    session_id = await on.session()
    await on.store.add_note(
        on.tenant_id, "kept", written_by="model", session_id=session_id, limit=3
    )

    assert (await on.client.delete(f"/v1/sessions/{session_id}")).status_code == 204

    assert await listed(on) == ["kept"]


async def test_with_memory_off_notes_are_still_read_and_deleted_but_not_added(
    harness: Harness,
) -> None:
    await harness.store.add_note(harness.tenant_id, "from before", written_by="user", limit=3)

    response = await harness.client.post("/v1/memories", json={"text": "more"})

    assert response.status_code == 409
    assert response.json()["error"]["kind"] == "memory_off"
    assert await listed(harness) == ["from before"]
    assert (await harness.client.delete("/v1/memories")).status_code == 204
    assert await listed(harness) == []


async def test_meta_says_whether_the_server_keeps_notes_and_how_long_one_may_be(
    harness: Harness, on: Harness
) -> None:
    assert (await harness.client.get("/v1/meta")).json()["memory"] is False
    meta = (await on.client.get("/v1/meta")).json()
    assert (meta["memory"], meta["limits"]["max_note_chars"]) == (True, 20)


async def test_a_session_asks_for_memory_only_where_the_server_has_it(
    harness: Harness, on: Harness
) -> None:
    asking = {"config": {"features": {"memory": True}}}

    refused = await harness.client.post("/v1/sessions", json=asking)
    made = await on.client.post("/v1/sessions", json=asking)

    assert refused.status_code == 422
    assert refused.json()["error"] == {
        "kind": "invalid_request",
        "message": "config.features.memory: memory is off on this server",
    }
    assert made.status_code == 201
    assert made.json()["config"]["features"]["memory"] is True
