from __future__ import annotations

from pathlib import Path

import pytest

from singletree.config import SandboxConfig
from singletree.events import UserMessage, WorkspaceSnapshotted
from singletree.sandbox.process import ProcessSandboxProvider
from singletree.server import history

from .harness import CountingStore, Harness, launch


async def session_with_two_snapshots(harness: Harness) -> str:
    """snap1 holds README.md and src/app/main.py; snap2 changes one, drops one and adds one.
    Between them the log has a point where the workspace could not be recorded, which every
    route here must pass over."""
    session_id = await harness.session()
    workspace = harness.sandboxes.workspaces.setdefault(session_id, {})
    workspace.update({"README.md": b"# readme", "src/app/main.py": b"print(1)"})
    assert await harness.sandboxes.snapshot(session_id) == "snap1"
    workspace.pop("README.md")
    workspace.update({"src/app/main.py": b"print(2)", "src/util.py": b"x = 1"})
    assert await harness.sandboxes.snapshot(session_id) == "snap2"
    await harness.store.append(
        session_id,
        [
            WorkspaceSnapshotted(snapshot_id="snap1"),
            WorkspaceSnapshotted(snapshot_id=None, reason="too_large"),
            WorkspaceSnapshotted(snapshot_id="snap2"),
        ],
    )
    return session_id


async def test_list_the_live_workspace(harness: Harness) -> None:
    session_id = await session_with_two_snapshots(harness)

    response = await harness.client.get(f"/v1/sessions/{session_id}/files")

    assert response.status_code == 200
    assert response.json() == {
        "entries": [
            {"path": "src/app/main.py", "is_dir": False, "size": 8},
            {"path": "src/util.py", "is_dir": False, "size": 5},
        ]
    }


async def test_list_a_snapshot_as_a_tree(harness: Harness) -> None:
    session_id = await session_with_two_snapshots(harness)

    response = await harness.client.get(f"/v1/sessions/{session_id}/files?snapshot=snap1")

    assert response.json() == {
        "entries": [
            {"path": "README.md", "is_dir": False, "size": 0},
            {"path": "src", "is_dir": True, "size": 0},
            {"path": "src/app", "is_dir": True, "size": 0},
            {"path": "src/app/main.py", "is_dir": False, "size": 0},
        ]
    }


async def test_read_a_live_file_as_opaque_bytes(harness: Harness) -> None:
    session_id = await session_with_two_snapshots(harness)
    harness.sandboxes.workspaces[session_id]["page.html"] = b"<script>alert(1)</script>\xff"

    response = await harness.client.get(
        f"/v1/sessions/{session_id}/files/content", params={"path": "./page.html"}
    )

    assert response.status_code == 200
    assert response.content == b"<script>alert(1)</script>\xff"
    assert response.headers["content-type"] == "application/octet-stream"
    assert response.headers["x-content-type-options"] == "nosniff"


async def test_read_a_file_from_a_snapshot(harness: Harness) -> None:
    session_id = await session_with_two_snapshots(harness)
    url = f"/v1/sessions/{session_id}/files/content"

    old = await harness.client.get(url, params={"path": "src/app/main.py", "snapshot": "snap1"})
    new = await harness.client.get(url, params={"path": "src/app/main.py", "snapshot": "snap2"})
    gone = await harness.client.get(url, params={"path": "README.md", "snapshot": "snap2"})

    assert (old.content, new.content) == (b"print(1)", b"print(2)")
    assert gone.status_code == 404
    assert gone.json()["error"]["kind"] == "not_found"


@pytest.mark.parametrize("path", ["missing.txt", "src", "src/app"])
async def test_a_missing_file_or_a_directory_is_404(harness: Harness, path: str) -> None:
    session_id = await session_with_two_snapshots(harness)

    response = await harness.client.get(
        f"/v1/sessions/{session_id}/files/content", params={"path": path}
    )

    assert response.status_code == 404
    assert response.json() == {"error": {"kind": "not_found", "message": f"no file {path}"}}


@pytest.mark.parametrize("path", ["../other/notes.txt", "/etc/passwd", "src/../../x", "a\x00b"])
@pytest.mark.parametrize("snapshot", [None, "snap1"])
async def test_a_path_that_leaves_the_workspace_is_refused(
    harness: Harness, path: str, snapshot: str | None
) -> None:
    session_id = await session_with_two_snapshots(harness)
    params = {"path": path} | ({"snapshot": snapshot} if snapshot else {})

    response = await harness.client.get(f"/v1/sessions/{session_id}/files/content", params=params)

    assert response.status_code == 422
    assert response.json()["error"]["kind"] == "invalid_request"


@pytest.mark.parametrize("path", ["n" * 300, "/".join(["d" * 200] * 30)])
async def test_a_path_too_long_for_a_file_is_refused_and_no_fault(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, path: str
) -> None:
    """With a real sandbox: a workspace that is a dict has no longest name."""
    real = ProcessSandboxProvider(SandboxConfig(driver="unsafe-process", root=tmp_path))
    monkeypatch.setattr(harness.sandboxes, "get", real.get)
    session_id = await harness.session()

    response = await harness.client.get(
        f"/v1/sessions/{session_id}/files/content", params={"path": path}
    )
    await real.close()

    assert response.status_code == 400
    assert response.json()["error"]["kind"] == "sandbox_error"
    assert "File name too long" in response.json()["error"]["message"]


async def test_reading_a_file_needs_a_path(harness: Harness) -> None:
    session_id = await session_with_two_snapshots(harness)

    response = await harness.client.get(f"/v1/sessions/{session_id}/files/content")

    assert response.status_code == 422


async def test_a_file_over_the_size_limit_is_413(harness: Harness) -> None:
    session_id = await harness.session()
    harness.sandboxes.workspaces[session_id] = {"big.bin": b"\0" * 1_000_001}

    response = await harness.client.get(
        f"/v1/sessions/{session_id}/files/content", params={"path": "big.bin"}
    )

    assert response.status_code == 413
    assert response.json()["error"]["kind"] == "file_too_large"


async def test_a_snapshot_file_over_the_size_limit_is_413(harness: Harness) -> None:
    """A snapshot may hold files far larger than the limit of a live read, and each read of
    one would otherwise be held in memory whole."""
    session_id = await harness.session()
    harness.sandboxes.workspaces[session_id] = {"big.bin": b"\0" * 1_000_001, "ok.bin": b"ok"}
    snapshot_id = await harness.sandboxes.snapshot(session_id)
    await harness.store.append(session_id, [WorkspaceSnapshotted(snapshot_id=snapshot_id)])
    url = f"/v1/sessions/{session_id}/files/content"

    big = await harness.client.get(url, params={"path": "big.bin", "snapshot": snapshot_id})
    small = await harness.client.get(url, params={"path": "ok.bin", "snapshot": snapshot_id})

    assert big.status_code == 413
    assert big.json()["error"]["kind"] == "file_too_large"
    assert small.content == b"ok"


async def test_diff_between_two_snapshots(harness: Harness) -> None:
    session_id = await session_with_two_snapshots(harness)

    response = await harness.client.get(
        f"/v1/sessions/{session_id}/diff", params={"from": "snap1", "to": "snap2"}
    )

    assert response.status_code == 200
    assert response.json() == {
        "changes": [
            {"path": "README.md", "change": "deleted"},
            {"path": "src/app/main.py", "change": "modified"},
            {"path": "src/util.py", "change": "added"},
        ]
    }


async def test_diff_without_from_is_everything_in_the_snapshot(harness: Harness) -> None:
    session_id = await session_with_two_snapshots(harness)

    response = await harness.client.get(f"/v1/sessions/{session_id}/diff", params={"to": "snap1"})

    assert response.json() == {
        "changes": [
            {"path": "README.md", "change": "added"},
            {"path": "src/app/main.py", "change": "added"},
        ]
    }


async def test_diff_needs_to(harness: Harness) -> None:
    session_id = await session_with_two_snapshots(harness)

    response = await harness.client.get(f"/v1/sessions/{session_id}/diff?from=snap1")

    assert response.status_code == 422


@pytest.mark.parametrize(
    "path",
    [
        "/files?snapshot=snap9",
        "/files/content?path=README.md&snapshot=snap9",
        "/diff?to=snap9",
        "/diff?from=snap9&to=snap1",
    ],
)
async def test_a_snapshot_the_log_does_not_record_is_404(harness: Harness, path: str) -> None:
    """The provider holds snap9 for this session, but nothing in the log vouches for it."""
    session_id = await session_with_two_snapshots(harness)
    harness.sandboxes.snapshots[session_id, "snap9"] = {"README.md": b"planted"}

    response = await harness.client.get(f"/v1/sessions/{session_id}{path}")

    assert response.status_code == 404
    assert response.json() == {"error": {"kind": "not_found", "message": "no snapshot snap9"}}


async def test_a_snapshot_is_looked_for_from_the_end_of_the_log(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(history, "_PAGE", 4)
    store = CountingStore()
    async with launch(store=store) as harness:
        session_id = await harness.session(
            [UserMessage(message_id=f"m{n}", text="hi") for n in range(40)]
        )
        harness.sandboxes.workspaces[session_id] = {"a.txt": b"one"}
        assert await harness.sandboxes.snapshot(session_id) == "snap1"
        await harness.store.append(session_id, [WorkspaceSnapshotted(snapshot_id="snap1")])

        found = await harness.client.get(f"/v1/sessions/{session_id}/files?snapshot=snap1")
        read_for_it = store.events_read
        missing = await harness.client.get(f"/v1/sessions/{session_id}/files?snapshot=snap9")

        assert found.json() == {"entries": [{"path": "a.txt", "is_dir": False, "size": 0}]}
        assert read_for_it == 4
        assert missing.status_code == 404
        assert store.events_read - read_for_it == 42
