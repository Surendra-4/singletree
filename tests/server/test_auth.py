from __future__ import annotations

import pytest

from singletree.events import UserMessage, WorkspaceSnapshotted
from singletree.store.memory import MemoryStore

from .harness import Harness, api_config, client_for, launch, local_client

# Every route that names a session: method, path after /v1/sessions/{id}, JSON body.
SESSION_ROUTES: list[tuple[str, str, dict[str, object] | None]] = [
    ("GET", "", None),
    ("PATCH", "", {"title": "mine now"}),
    ("DELETE", "", None),
    ("POST", "/messages", {"text": "hello"}),
    ("GET", "/family", None),
    ("GET", "/events", None),
    ("GET", "/stream", None),
    ("POST", "/approvals", {"call_id": "c1", "decision": "allow"}),
    ("POST", "/cancel", None),
    ("POST", "/fork", {"at_seq": 1}),
    ("GET", "/files", None),
    ("GET", "/files?snapshot=snap1", None),
    ("GET", "/files/content?path=notes.txt", None),
    ("GET", "/files/content?path=notes.txt&snapshot=snap1", None),
    ("GET", "/diff?to=snap1", None),
    ("GET", "/export", None),
]
OTHER_ROUTES: list[tuple[str, str]] = [
    ("GET", "/v1/meta"),
    ("GET", "/v1/sessions"),
    ("POST", "/v1/sessions"),
    ("POST", "/v1/sessions/import"),
]


async def session_with_files(harness: Harness) -> str:
    session_id = await harness.session([UserMessage(message_id="m1", text="secret plans")])
    harness.sandboxes.workspaces[session_id] = {"notes.txt": b"secret"}
    snapshot_id = await harness.sandboxes.snapshot(session_id)
    assert snapshot_id == "snap1"
    await harness.store.append(session_id, [WorkspaceSnapshotted(snapshot_id=snapshot_id)])
    return session_id


@pytest.mark.parametrize(("method", "path", "body"), SESSION_ROUTES)
async def test_another_tenants_session_does_not_exist(
    harness: Harness, method: str, path: str, body: dict[str, object] | None
) -> None:
    session_id = await session_with_files(harness)
    before = await harness.store.get_session(session_id)
    stranger = await harness.other_tenant()

    response = await stranger.request(method, f"/v1/sessions/{session_id}{path}", json=body)

    assert response.status_code == 404
    assert response.json() == {
        "error": {"kind": "not_found", "message": f"no session {session_id}"}
    }
    assert await harness.store.get_session(session_id) == before
    assert harness.sandboxes.destroyed == []
    assert harness.sandboxes.clones == []


@pytest.mark.parametrize(
    ("method", "path", "body"),
    # An open stream never completes over this transport; test_stream.py covers the owner's.
    [route for route in SESSION_ROUTES if route[1] != "/stream"],
)
async def test_the_owner_reaches_every_session_route(
    harness: Harness, method: str, path: str, body: dict[str, object] | None
) -> None:
    """The counterpart of the test above: its 404s come from ownership, not from bad requests."""
    session_id = await session_with_files(harness)

    response = await harness.client.request(method, f"/v1/sessions/{session_id}{path}", json=body)

    assert response.status_code in (200, 201, 202, 204, 409)


async def test_a_tenant_lists_only_its_own_sessions(harness: Harness) -> None:
    session_id = await harness.session()
    stranger = await harness.other_tenant()
    theirs = (await stranger.post("/v1/sessions")).json()["id"]

    mine = (await harness.client.get("/v1/sessions")).json()["sessions"]
    others = (await stranger.get("/v1/sessions")).json()["sessions"]

    assert [s["id"] for s in mine] == [session_id]
    assert [s["id"] for s in others] == [theirs]


@pytest.mark.parametrize(
    ("method", "path"),
    [*OTHER_ROUTES, *((method, f"/v1/sessions/ses_x{path}") for method, path, _ in SESSION_ROUTES)],
)
@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer st_not-a-real-key"},
        {"Authorization": "Bearer "},
        {"Authorization": "Basic dXNlcjpwYXNz"},
    ],
    ids=["no header", "unknown key", "empty key", "wrong scheme"],
)
async def test_every_api_route_needs_a_valid_key(
    harness: Harness, method: str, path: str, headers: dict[str, str]
) -> None:
    anonymous = client_for(harness.app, None)

    response = await anonymous.request(method, path, headers=headers)

    assert response.status_code == 401
    assert response.json()["error"]["kind"] == "unauthorized"
    assert response.headers["www-authenticate"] == "Bearer"


async def test_a_revoked_key_stops_working(harness: Harness) -> None:
    key, secret = await harness.store.create_api_key(harness.tenant_id, label="ci")
    client = client_for(harness.app, secret)
    assert (await client.get("/v1/sessions")).status_code == 200

    await harness.store.revoke_api_key(key.id)

    assert (await client.get("/v1/sessions")).status_code == 401


async def test_the_bearer_scheme_is_case_insensitive(harness: Harness) -> None:
    anonymous = client_for(harness.app, None)

    response = await anonymous.get(
        "/v1/sessions", headers={"Authorization": f"bearer {harness.secret}"}
    )

    assert response.status_code == 200


async def test_auth_none_serves_one_local_tenant_without_keys() -> None:
    async with launch(config=api_config(auth="none")) as harness:
        anonymous = local_client(harness.app)

        created = await anonymous.post("/v1/sessions")

        assert created.status_code == 201
        local = await harness.store.get_tenant_by_name("local")
        assert local is not None
        assert created.json()["tenant_id"] == local.id
        assert (await anonymous.get("/v1/meta")).json()["auth"] == "none"


async def test_auth_none_finds_its_tenant_again_after_a_restart() -> None:
    store = MemoryStore()
    async with launch(config=api_config(auth="none"), store=store) as first:
        session_id = (await local_client(first.app).post("/v1/sessions")).json()["id"]

    async with launch(config=api_config(auth="none"), store=store) as second:
        listed = (await local_client(second.app).get("/v1/sessions")).json()["sessions"]

    assert [s["id"] for s in listed] == [session_id]
