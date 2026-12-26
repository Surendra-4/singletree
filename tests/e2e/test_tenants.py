from __future__ import annotations

from pathlib import Path

from .stack import Client, config_for, serving, tool


def every_request_on(session_id: str) -> list[tuple[str, str, dict[str, object] | None]]:
    """One request to each route that names a session: method, path and body."""
    session = f"/v1/sessions/{session_id}"
    return [
        ("GET", session, None),
        ("PATCH", session, {"title": "mine now"}),
        ("POST", f"{session}/messages", {"text": "!say hello"}),
        ("GET", f"{session}/family", None),
        ("GET", f"{session}/events", None),
        ("GET", f"{session}/stream", None),
        ("POST", f"{session}/approvals", {"call_id": "call_1", "decision": "allow"}),
        ("POST", f"{session}/cancel", None),
        ("POST", f"{session}/fork", {"at_seq": 1}),
        ("GET", f"{session}/files", None),
        ("GET", f"{session}/files/content?path=secret.txt", None),
        ("GET", f"{session}/diff?to=snap_1", None),
        ("GET", f"{session}/export", None),
        ("DELETE", session, None),
    ]


async def test_a_tenant_cannot_see_or_touch_a_session_of_another_tenant(tmp_path: Path) -> None:
    async with (
        serving(config_for(tmp_path, auth="api_key")) as server,
        Client(server.url, await server.key("alice")) as alice,
        Client(server.url, await server.key("bob")) as bob,
        Client(server.url) as nobody,
    ):
        hers = await alice.create_session()
        await alice.ask(hers, tool("write_file", path="secret.txt", content="alice's\n"))
        log = await alice.log(hers)

        for method, path, body in every_request_on(hers):
            refused = await bob.http.request(method, path, json=body)
            assert refused.status_code == 404, (method, path)
            assert refused.json()["error"]["kind"] == "not_found"
            unknown = await nobody.http.request(method, path, json=body)
            assert unknown.status_code == 401, (method, path)

        assert (await bob.http.get("/v1/sessions")).json()["sessions"] == []
        listed = (await alice.http.get("/v1/sessions")).json()["sessions"]
        assert [record["id"] for record in listed] == [hers]
        assert await alice.log(hers) == log

        # The same path in two tenants' sessions is two files.
        his = await bob.create_session()
        await bob.ask(his, tool("write_file", path="secret.txt", content="bob's\n"))
        assert (await alice.file(hers, "secret.txt")).content == b"alice's\n"
        assert (await bob.file(his, "secret.txt")).content == b"bob's\n"
        assert (await alice.http.get(f"/v1/sessions/{his}")).status_code == 404
