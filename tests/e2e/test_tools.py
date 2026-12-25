from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest

from singletree.config import SandboxConfig
from singletree.events import RunCompleted, ToolCompleted, ToolRequested, WorkspaceSnapshotted

from .stack import Client, config_for, of, serving, tool

CONTENT = b"hello from the tool\n"
WRITE = tool("write_file", path="notes/hello.txt", content=CONTENT.decode())


async def write_and_read_back(client: Client) -> str:
    """Have the model write a file, then find it in every view the API has of the workspace.
    Returns the session."""
    session_id = await client.create_session()
    events = await client.ask(session_id, WRITE)

    (requested,) = [r for r in of(events, ToolRequested) if r.origin == "model"]
    (result,) = [c for c in of(events, ToolCompleted) if c.call_id == requested.call.call_id]
    (snapshot,) = of(events, WorkspaceSnapshotted)
    (completed,) = of(events, RunCompleted)
    assert (requested.call.name, requested.decision, requested.rule) == (
        "write_file",
        "allow",
        "auto",
    )
    assert result.ok
    assert result.output.startswith("Wrote notes/hello.txt")
    assert (snapshot.call_id, snapshot.files_changed) == (requested.call.call_id, 1)
    assert completed.final_text == f"Done. The tool returned: {result.output}"

    files = f"/v1/sessions/{session_id}/files"
    live = (await client.http.get(files)).json()["entries"]
    assert [(e["path"], e["is_dir"]) for e in live] == [
        ("notes", True),
        ("notes/hello.txt", False),
    ]
    assert live[1]["size"] == len(CONTENT)
    assert (await client.file(session_id, "notes/hello.txt")).content == CONTENT

    recorded = (await client.http.get(files, params={"snapshot": snapshot.snapshot_id})).json()
    assert [e["path"] for e in recorded["entries"]] == ["notes", "notes/hello.txt"]
    kept = await client.file(session_id, "notes/hello.txt", snapshot=snapshot.snapshot_id)
    assert kept.content == CONTENT
    diff = await client.http.get(
        f"/v1/sessions/{session_id}/diff", params={"to": snapshot.snapshot_id}
    )
    assert diff.json() == {"changes": [{"path": "notes/hello.txt", "change": "added"}]}
    await client.replays(session_id)
    return session_id


async def test_a_file_the_model_writes_is_listed_served_snapshotted_and_diffed(
    client: Client,
) -> None:
    await write_and_read_back(client)


async def docker(*arguments: str) -> str:
    process = await asyncio.create_subprocess_exec(
        "docker", *arguments, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL
    )
    output, _ = await process.communicate()
    return output.decode().strip()


@pytest.mark.docker
async def test_in_a_container_the_command_runs_as_the_harness_user_without_a_network(
    tmp_path: Path,
) -> None:
    sandbox = SandboxConfig(driver="docker", root=tmp_path / "workspaces", memory_mb=256, pids=64)
    try:
        if not await docker("image", "inspect", "--format", "{{.Id}}", sandbox.image):
            pytest.skip(f"docker or the image {sandbox.image} is not available")
    except FileNotFoundError:
        pytest.skip("the docker command is not installed")
    try:
        async with (
            serving(config_for(tmp_path, sandbox=sandbox)) as server,
            Client(server.url) as client,
        ):
            session_id = await write_and_read_back(client)
            assert await docker("ps", "--quiet", "--filter", f"name=st-{session_id}")

            events = await client.ask(session_id, tool("run", command="id -u; ls /sys/class/net"))

            status, uid, *interfaces = of(events, ToolCompleted)[-1].output.splitlines()
            assert status == "exit code 0"
            assert uid == str(os.getuid()) != "0"
            assert interfaces == ["lo"]

            deleted = await client.http.delete(f"/v1/sessions/{session_id}")
            assert deleted.status_code == 204
            assert not await docker("ps", "--all", "--quiet", "--filter", f"name=st-{session_id}")
    finally:
        left = await docker(
            "ps", "--all", "--quiet", "--filter", f"label=singletree.root={sandbox.root.resolve()}"
        )
        if left:
            await docker("rm", "--force", *left.split())
