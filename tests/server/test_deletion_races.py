"""Deleting while something else is under way: whatever comes first, no file stays behind that no
session refers to, and no session loses a part of its files.

`interject` puts one operation into the middle of another, at a place the test names, and runs
it to its end there. So each order of events is made to happen, not waited for."""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import AsyncIterator, Callable, Coroutine
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import httpx
import pytest

from singletree import deletion
from singletree.config import SandboxConfig
from singletree.events import (
    EventData,
    MessageDelivered,
    RunCompleted,
    RunStarted,
    SessionConfig,
    UserMessage,
    WorkspaceSnapshotted,
)
from singletree.protocols import EventStore, Sandbox
from singletree.sandbox import snapshots
from singletree.sandbox.process import ProcessSandboxProvider
from singletree.server import create_app

from .harness import api_config, client_for, launch, local_client, make_runtime

PLACES = {
    "copy": (snapshots.shutil, "copyfileobj"),  # the first file of the new workspace
    "link": (snapshots.os, "link"),  # the first piece of the parent's history
    "rename": (snapshots.os, "rename"),  # what is finished gets its name
}


def interject(
    monkeypatch: pytest.MonkeyPatch,
    place: tuple[object, str],
    act: Callable[[], Coroutine[None, None, object]],
    *,
    after: bool,
) -> None:
    """Run `act` on the event loop when a worker thread next calls the function at `place`: just
    before the call, or just after it."""
    owner, name = place
    real = getattr(owner, name)
    loop = asyncio.get_running_loop()
    waiting = [act]

    def interjected(*args: object, **kwargs: object) -> object:
        if after:
            result = real(*args, **kwargs)
        if waiting:
            asyncio.run_coroutine_threadsafe(waiting.pop()(), loop).result(timeout=20)
        return result if after else real(*args, **kwargs)

    monkeypatch.setattr(owner, name, interjected)


def on_disk(root: Path) -> set[str]:
    """The names of everything the sandbox root holds: a session's id for what is a session's,
    and any other name for what was left half-made."""
    kept_apart = (".snapshots", ".idle")
    return {
        name
        for path in root.iterdir()
        for name in ([p.name for p in path.iterdir()] if path.name in kept_apart else [path.name])
    }


@dataclass
class Served:
    client: httpx.AsyncClient
    store: EventStore
    sandboxes: ProcessSandboxProvider
    tenant_id: str
    root: Path

    async def sessions(self) -> set[str]:
        return {s.id for s in await self.store.list_sessions(self.tenant_id, limit=1000)}

    async def session_with_two_snapshots(self) -> str:
        record = await self.store.create_session(self.tenant_id, SessionConfig())
        sandbox = await self.sandboxes.get(record.id, self.tenant_id)
        for n in ("1", "2"):
            await sandbox.write_file(f"{n}.txt", n.encode())
            await self.record_workspace(record.id, n)
        return record.id

    async def record_workspace(self, session_id: str, n: str) -> None:
        """A run that ends with a snapshot of the files as they are now: five events."""
        events: list[EventData] = [
            UserMessage(message_id=n, text=n),
            RunStarted(run_id=n),
            MessageDelivered(message_id=n),
            WorkspaceSnapshotted(snapshot_id=await self.sandboxes.snapshot(session_id)),
            RunCompleted(run_id=n, status="completed"),
        ]
        await self.store.append(session_id, events)


@pytest.fixture
async def served(tmp_path: Path) -> AsyncIterator[Served]:
    """The app over the memory store and real files."""
    root = tmp_path / "workspaces"
    sandboxes = ProcessSandboxProvider(SandboxConfig(driver="unsafe-process", root=root))
    runtime = dataclasses.replace(make_runtime(api_config()), sandboxes=sandboxes)
    app = create_app(runtime)
    async with app.router.lifespan_context(app):
        tenant = await runtime.store.create_tenant("first")
        _, secret = await runtime.store.create_api_key(tenant.id)
        async with client_for(app, secret) as client:
            yield Served(client, runtime.store, sandboxes, tenant.id, root)


# ---- a fork


@pytest.mark.parametrize("gone", ["child", "parent", "tenant"])
@pytest.mark.parametrize("after", [False, True], ids=["before", "after"])
@pytest.mark.parametrize("place", list(PLACES))
async def test_a_deletion_in_the_middle_of_a_fork_leaves_whole_sessions_or_nothing(
    served: Served, monkeypatch: pytest.MonkeyPatch, place: str, after: bool, gone: str
) -> None:
    parent = await served.session_with_two_snapshots()

    async def delete() -> None:
        if gone == "tenant":
            await deletion.delete_tenant(served.store, served.sandboxes, served.tenant_id)
            return
        (child,) = await served.sessions() - {parent}
        doomed = child if gone == "child" else parent
        await deletion.delete_session(served.store, served.sandboxes, doomed)

    interject(monkeypatch, PLACES[place], delete, after=after)

    forked = await served.client.post(f"/v1/sessions/{parent}/fork", json={"at_seq": 11})

    sessions = await served.sessions()
    assert forked.status_code in (201, 404), forked.text
    assert on_disk(served.root) <= sessions
    if forked.status_code == 201:
        child = forked.json()["id"]
        assert child in sessions
        assert await names(served, child) == {"1.txt", "2.txt"}
        first, second = [
            event.data.snapshot_id
            for event in await served.store.read(child)
            if isinstance(event.data, WorkspaceSnapshotted)
        ]
        assert await names(served, child, snapshot=first) == {"1.txt"}
        assert await names(served, child, snapshot=second) == {"1.txt", "2.txt"}
    else:
        assert sessions <= {parent}


async def names(served: Served, session_id: str, **query: str | None) -> set[str]:
    listed = await served.client.get(f"/v1/sessions/{session_id}/files", params=query)
    assert listed.status_code == 200, listed.text
    return {entry["path"] for entry in listed.json()["entries"]}


# ---- requests that a deletion overtakes


@pytest.mark.parametrize("route", ["files", "files/content?path=1.txt"])
async def test_a_file_request_that_a_deletion_overtakes_makes_no_new_workspace(
    served: Served, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    session_id = await served.session_with_two_snapshots()
    get = served.sandboxes.get

    async def overtaken(wanted: str, tenant_id: str) -> Sandbox:
        await deletion.delete_session(served.store, served.sandboxes, wanted)
        return await get(wanted, tenant_id)

    monkeypatch.setattr(served.sandboxes, "get", overtaken)

    answer = await served.client.get(f"/v1/sessions/{session_id}/{route}")

    assert answer.status_code == 404
    assert on_disk(served.root) == set()


async def test_an_import_whose_tenant_is_deleted_during_the_upload_stores_nothing(
    served: Served,
) -> None:
    """The key is checked when the request comes, and the body may take minutes after that."""
    session_id = await served.session_with_two_snapshots()
    log = (await served.client.get(f"/v1/sessions/{session_id}/export")).content

    async def upload() -> AsyncIterator[bytes]:
        yield log[:100]
        await deletion.delete_tenant(served.store, served.sandboxes, served.tenant_id)
        yield log[100:]

    answer = await served.client.post(
        "/v1/sessions/import", content=upload(), headers={"Content-Type": "application/x-ndjson"}
    )

    assert answer.status_code == 404
    assert await served.sessions() == set()
    used = await served.store.read_usage(served.tenant_id, since=date.min, until=date.max)
    assert used.sessions == 0


async def test_a_server_without_keys_goes_on_after_its_tenant_was_deleted() -> None:
    """It has one tenant, `local`, and no restart is needed to have it again."""
    async with launch(config=api_config(auth="none")) as harness:
        client = local_client(harness.app)
        before = (await client.post("/v1/sessions")).json()
        await deletion.delete_tenant(harness.store, harness.sandboxes, before["tenant_id"])

        listed = await asyncio.gather(*(client.get("/v1/sessions") for _ in range(3)))
        created = await client.post("/v1/sessions")
        await client.aclose()

        assert [answer.json()["sessions"] for answer in listed] == [[]] * 3
        assert created.status_code == 201
        (local,) = [t for t in await harness.store.list_tenants() if t.name == "local"]
        assert created.json()["tenant_id"] == local.id != before["tenant_id"]


# ---- a workspace that no path reaches the end of


@pytest.mark.parametrize(
    ("levels", "name"), [(40, "n" * 200), (3000, "d")], ids=["long names", "many levels"]
)
async def test_a_session_with_directories_too_deep_for_a_path_is_forked_and_deleted(
    served: Served, levels: int, name: str
) -> None:
    """A command that goes down with `cd` gets deeper than the 4,096 bytes a path may have."""
    parent = await served.session_with_two_snapshots()
    dig = (
        f"import os\nfor _ in range({levels}): os.mkdir('{name}'); os.chdir('{name}')\n"
        "open('bottom.txt', 'w').write('deep')"
    )
    sandbox = await served.sandboxes.get(parent, served.tenant_id)
    dug = await sandbox.exec(f'python3 -c "{dig}"', timeout_s=30)
    assert dug.exit_code == 0, dug.stderr
    await served.record_workspace(parent, "3")

    forked = await served.client.post(f"/v1/sessions/{parent}/fork", json={"at_seq": 16})

    assert forked.status_code == 201, forked.text
    child = forked.json()["id"]
    for session_id in (parent, child):
        assert {"1.txt", "2.txt", name} <= await names(served, session_id)
    for session_id in (parent, child):
        assert (await served.client.delete(f"/v1/sessions/{session_id}")).status_code == 204
    assert on_disk(served.root) == set()
    assert await served.store.list_deleted_sessions() == []
