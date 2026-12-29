from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.routing import iter_route_contexts

from singletree.config import AdminConfig, OidcConfig
from singletree.events import UserMessage, WorkspaceSnapshotted
from singletree.server import static
from singletree.server.state import Auth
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
    ("GET", "/v1/memories"),
    ("POST", "/v1/memories"),
    ("DELETE", "/v1/memories"),
]


# The routes anyone may call. One more needs a reason, and a line in docs/SECURITY.md.
OPEN_ROUTES = {
    "/healthz",
    "/readyz",
    "/metrics",
    "/robots.txt",  # tells search engines to list nothing
    "/",  # where the API is, when no UI is built
    "/{path:path}",  # the files of the UI
    "/v1/admin/login",  # the way into the admin page: it takes a one-time code, and checks it
    "/v1/auth/config",  # how to sign in, asked before anyone has: the mode and a name
}
API_DOCS_ROUTES = {"/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"}
# The admin page on, so that its routes answer as they do where it is used.
ADA = "ada@example.com"
ADMIN_ON = AdminConfig(emails=(ADA,))


def url_of(path: str) -> str:
    return re.sub(r"{[^}]*}", "x", path)


def routes_of(app: FastAPI) -> set[tuple[str, str]]:
    """Every method and path the app answers. A route of a kind that has no methods, such as a
    mounted app or a WebSocket, is listed as a GET, so it cannot be overlooked either."""
    return {
        (method, str(route.path))
        for route in iter_route_contexts(app.routes)
        for method in route.methods or {"GET"}
    }


async def unguarded_routes(app: FastAPI, is_open: set[str]) -> set[tuple[str, str]]:
    """The routes outside the list that do not refuse a request without a key."""
    anonymous = client_for(app, None)
    unguarded = set()
    for method, path in routes_of(app):
        if path in is_open:
            continue
        answer = await anonymous.request(method, url_of(path))
        # Past 30 requests without a key in a minute the refusal is a 429.
        if answer.status_code not in (401, 429):
            unguarded.add((method, path))
    return unguarded


def admin_routes(app: FastAPI) -> set[tuple[str, str]]:
    """Every route of the admin page but the sign-in."""
    return {
        (method, path)
        for method, path in routes_of(app)
        if path.startswith("/v1/admin/") and path != "/v1/admin/login"
    }


async def admin_token(harness: Harness) -> str:
    code, _ = await harness.store.create_admin_code(ADA, ttl_s=60)
    redeemed = await harness.store.redeem_admin_code(code, emails=(ADA,), session_s=60)
    assert redeemed is not None
    return redeemed[1]


async def misguarded_admin_routes(harness: Harness) -> set[tuple[str, str]]:
    """The routes of the admin page that let in a request without a session of it, one with an
    API key included, or that keep out one that has a session."""
    anonymous, keyed = client_for(harness.app, None), client_for(harness.app, harness.secret)
    wrong = set()
    for method, path in admin_routes(harness.app):
        admin = client_for(harness.app, await admin_token(harness))  # sign-out ends one
        for client, is_refused in ((anonymous, True), (keyed, True), (admin, False)):
            answer = await client.request(method, url_of(path))
            if (answer.status_code == 401) != is_refused:
                wrong.add((method, path))
    return wrong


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


@pytest.mark.parametrize("api_docs", [False, True])
@pytest.mark.parametrize("ui_is_built", [False, True])
async def test_a_route_without_a_key_is_on_the_list_of_open_routes(
    api_docs: bool, ui_is_built: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Asks the app itself which routes it has, so that a new one cannot be forgotten here."""
    if ui_is_built:
        (tmp_path / "index.html").write_text("<!doctype html>")
    monkeypatch.setattr(static, "STATIC_DIR", tmp_path)
    is_open = OPEN_ROUTES | (API_DOCS_ROUTES if api_docs else set())
    async with launch(config=api_config(api_docs=api_docs, admin=ADMIN_ON)) as harness:
        routes = routes_of(harness.app)
        assert await unguarded_routes(harness.app, is_open) == set()

    # The walk found the routes that the tests above list by hand.
    listed = {(m, "/v1/sessions/{session_id}" + p.partition("?")[0]) for m, p, _ in SESSION_ROUTES}
    assert listed | set(OTHER_ROUTES) <= routes


async def test_with_an_identity_provider_every_route_still_asks_who_it_is() -> None:
    oidc = OidcConfig(
        issuer="https://id.example.com", client_id="x", public_url="https://st.example.com"
    )
    async with launch(config=api_config(auth="oidc", oidc=oidc, admin=ADMIN_ON)) as harness:
        is_open = OPEN_ROUTES | {"/v1/auth/login", "/v1/auth/callback"}  # a sign-in passes these

        assert ("GET", "/v1/auth/me") in routes_of(harness.app)
        assert await unguarded_routes(harness.app, is_open) == set()


async def test_a_new_route_without_a_key_is_noticed() -> None:
    """Also when it comes with a router, which the app does not list route by route."""
    router = APIRouter(prefix="/v1")

    @router.get("/sessions/{session_id}/notes")
    async def notes(session_id: str) -> str:
        return "for anyone"

    async with launch(config=api_config(admin=ADMIN_ON)) as harness:
        harness.app.include_router(router)

        assert await unguarded_routes(harness.app, OPEN_ROUTES) == {
            ("GET", "/v1/sessions/{session_id}/notes")
        }


async def test_every_admin_route_takes_an_admin_session_and_no_api_key() -> None:
    async with launch(config=api_config(admin=ADMIN_ON)) as harness:
        assert ("GET", "/v1/admin/overview") in admin_routes(harness.app)
        assert ("POST", "/v1/admin/logout") in admin_routes(harness.app)

        assert await misguarded_admin_routes(harness) == set()


async def test_an_admin_token_opens_no_other_route() -> None:
    async with launch(config=api_config(admin=ADMIN_ON)) as harness:
        admin = client_for(harness.app, await admin_token(harness))
        others = {
            (method, path)
            for method, path in routes_of(harness.app) - admin_routes(harness.app)
            if path not in OPEN_ROUTES
        }
        assert set(OTHER_ROUTES) <= others

        answers = {
            (method, path): (await admin.request(method, url_of(path))).status_code
            for method, path in others
        }

    # Past 30 refusals of one address in a minute the answer is 429.
    assert {route: status for route, status in answers.items() if status not in (401, 429)} == {}


async def test_a_new_admin_route_without_the_admin_check_is_noticed() -> None:
    router = APIRouter(prefix="/v1/admin")

    @router.get("/open")
    async def for_anyone() -> str:
        return "for anyone"

    @router.get("/keyed")
    async def for_any_tenant(who: Auth) -> str:
        return "for any API key"

    async with launch(config=api_config(admin=ADMIN_ON)) as harness:
        harness.app.include_router(router)

        assert await misguarded_admin_routes(harness) == {
            ("GET", "/v1/admin/open"),
            ("GET", "/v1/admin/keyed"),
        }


async def test_with_the_admin_page_off_every_admin_route_is_not_found() -> None:
    async with launch() as harness:
        routes = admin_routes(harness.app) | {("POST", "/v1/admin/login")}
        assert len(routes) > 3
        for client in (client_for(harness.app, None), harness.client):
            for method, path in routes:
                answer = await client.request(method, url_of(path))

                assert answer.status_code == 404, (method, path)
                assert answer.json()["error"]["kind"] == "not_found"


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
