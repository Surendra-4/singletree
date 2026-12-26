from __future__ import annotations

import logging
from pathlib import Path

import pytest

from singletree.deletion import delete_tenant

from .stack import LONG_ANSWER, SLOW, Client, config_for, eventually, serving, tool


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


async def test_deleting_a_tenant_at_work_ends_its_runs_and_raises_no_alarm(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="singletree")
    async with (
        serving(config_for(tmp_path, auth="api_key")) as server,
        Client(server.url, await server.key("alice")) as alice,
    ):
        sessions = [await alice.create_session(model=SLOW) for _ in range(2)]
        for session_id in sessions:
            async with alice.stream(session_id) as stream:
                await alice.say(session_id, LONG_ANSWER)
                await stream.until_delta()
        tenant_id = (await alice.http.get(f"/v1/sessions/{sessions[0]}")).json()["tenant_id"]

        await delete_tenant(server.runtime.store, server.runtime.sandboxes, tenant_id)

        async def ended() -> set[str]:
            said = "session deleted while it was at work"
            return {r.session_id for r in caplog.records if r.getMessage() == said}

        await eventually(ended, lambda seen: seen == set(sessions))
        failures = server.runtime.metrics.registry.get_sample_value(
            "singletree_worker_failures_total", {"kind": "drive"}
        )

    assert failures == 0
    alarms = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert {r.name for r in alarms if r.name.startswith("singletree")} == {
        "singletree.sandbox.process"  # which says at the start that it isolates nothing
    }
