"""An id that cannot be a session's is an ordinary 404, whatever database the server is on."""

from __future__ import annotations

import dataclasses

import pytest

from server.harness import api_config, client_for, make_runtime
from singletree.protocols import NotFound, SessionRecord
from singletree.server import create_app

from .conftest import Backend

IMPOSSIBLE = ["%00", "ses_1%00", "%00ses_1", "ses_%ED%A0%80", "caf%C3%A9", ".ses", "s" * 65]


@pytest.mark.parametrize("session_id", IMPOSSIBLE)
async def test_an_id_that_cannot_be_a_sessions_is_404_and_no_store_is_asked(
    backend: Backend, monkeypatch: pytest.MonkeyPatch, session_id: str
) -> None:
    store = backend.store
    tenant = await store.create_tenant("acme")
    _, secret = await store.create_api_key(tenant.id)
    asked: list[str] = []

    async def noting(session_id: str, *, tenant_id: str | None = None) -> SessionRecord | None:
        asked.append(session_id)
        return None

    monkeypatch.setattr(store, "get_session", noting)
    app = create_app(dataclasses.replace(make_runtime(api_config()), store=store))
    path = f"/v1/sessions/{session_id}"
    async with client_for(app, secret) as client:
        answers = [
            await client.get(path),
            await client.get(f"{path}/family"),
            await client.get(f"{path}/files"),
            await client.post(f"{path}/messages", json={"text": "hi"}),
            await client.delete(path),
        ]

    assert [answer.status_code for answer in answers] == [404] * 5
    assert {answer.json()["error"]["kind"] for answer in answers} == {"not_found"}
    assert asked == []


async def test_a_store_that_is_asked_for_such_an_id_finds_no_session(backend: Backend) -> None:
    """PostgreSQL cannot hold U+0000 in a text, and must not fail over being asked for one."""
    store = backend.store

    assert await store.get_session("ses_1\0") is None
    with pytest.raises(NotFound):
        await store.read("ses_1\0", limit=1)
