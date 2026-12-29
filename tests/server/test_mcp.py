"""What the server says and does about MCP servers: sessions, meta, readiness and deletion."""

from __future__ import annotations

import contextlib
import sys
from collections.abc import AsyncIterator
from pathlib import Path

from singletree.config import McpServerConfig
from singletree.events import Budgets, SessionConfig
from singletree.mcpclient import McpManager
from singletree.protocols import ToolContext

from .harness import Harness, launch

_DEMO = Path(__file__).parents[1] / "mcpclient" / "demo_server.py"


@contextlib.asynccontextmanager
async def with_servers() -> AsyncIterator[tuple[Harness, McpManager]]:
    """A server with the demo MCP server, and with one that does not answer."""
    demo = McpServerConfig(
        name="demo", command=(sys.executable, str(_DEMO)), tools=("echo", "note"), timeout_s=30
    )
    gone = McpServerConfig(name="gone", command=("/nonexistent/mcp-server",))
    manager = McpManager((demo, gone))
    await manager.start()
    async with launch(mcp=manager) as harness:
        yield harness, manager


async def test_a_session_asks_for_servers_by_name_and_an_unknown_name_is_refused() -> None:
    async with with_servers() as (harness, _):
        made = await harness.client.post(
            "/v1/sessions",
            json={"config": {"features": {"mcp": ["demo", "gone"]}, "tools": ["demo_echo"]}},
        )
        refused = await harness.client.post(
            "/v1/sessions", json={"config": {"features": {"mcp": ["other"]}}}
        )
        unnamed = await harness.client.post(
            "/v1/sessions", json={"config": {"tools": ["demo_echo"]}}
        )

    assert made.status_code == 201
    assert made.json()["config"]["features"]["mcp"] == ["demo", "gone"]
    assert refused.status_code == 422
    assert refused.json()["error"]["message"] == (
        "config.features.mcp: no MCP server is named 'other'; configured servers: demo, gone"
    )
    assert unnamed.status_code == 422


async def test_a_server_without_mcp_servers_refuses_the_switch(harness: Harness) -> None:
    response = await harness.client.post(
        "/v1/sessions", json={"config": {"features": {"mcp": ["demo"]}}}
    )

    assert response.status_code == 422
    assert response.json()["error"]["message"].endswith("configured servers: none")


async def test_meta_and_readiness_name_the_servers_without_making_the_server_unready() -> None:
    async with with_servers() as (harness, _):
        meta = (await harness.client.get("/v1/meta")).json()
        ready = await harness.client.get("/readyz")
        metrics = (await harness.client.get("/metrics")).text

    assert meta["mcp"] == [
        {"name": "demo", "tools": ["demo_echo", "demo_note"]},
        {"name": "gone", "tools": []},
    ]
    assert ready.status_code == 200
    assert ready.json()["checks"]["mcp:demo"] is True
    assert ready.json()["checks"]["mcp:gone"] is False
    assert 'singletree_ready{check="mcp:gone"} 0.0' in metrics


async def test_deleting_a_session_closes_its_connection(tmp_path: Path) -> None:
    async with with_servers() as (harness, manager):
        session_id = await harness.session()
        config = SessionConfig.model_validate({"features": {"mcp": ["demo"]}})
        offered = await manager.offer(config, None)
        assert offered is not None
        context = ToolContext(
            call_id="call_1",
            sandbox=await harness.sandboxes.get(session_id, harness.tenant_id),
            budgets=Budgets(),
            session_id=session_id,
            tenant_id=harness.tenant_id,
        )
        result = await manager.tool(offered.tools[0]).run({"text": "hi"}, context)
        held = list(manager._servers["demo"].running)

        response = await harness.client.delete(f"/v1/sessions/{session_id}")

    assert result.output == "hi"
    assert response.status_code == 204
    assert [connection.task.done() for connection in held] == [True]
