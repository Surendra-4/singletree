"""The admin page as an operator gets into it: the server is running, and a sign-in link is made
beside it on the command line."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path

import httpx
import pytest

from singletree.config import AdminConfig, ServerConfig

from .stack import ServerProcess, config_for, free_port, run_command

Start = Callable[[ServerConfig], Awaitable[ServerProcess]]


async def signs_in_with_a_link(
    directory: Path, start: Start, store: str, **changes: object
) -> None:
    admins = AdminConfig(emails=("ada@example.com",))
    config = config_for(directory, port=free_port(), auth="api_key", admin=admins, **changes)
    server = await start(config)
    await run_command(config, "tenants", "create", "bea", "--email", "bea@example.com")

    link = (await run_command(config, "admin", "link", "ada@example.com")).strip()

    address, _, code = link.partition("#code=")
    assert address == f"{server.url}/admin"
    async with httpx.AsyncClient(base_url=server.url) as http:
        signed_in = await http.post("/v1/admin/login", json={"code": code})
        assert signed_in.status_code == 200, signed_in.text
        http.headers["Authorization"] = f"Bearer {signed_in.json()['token']}"
        overview = (await http.get("/v1/admin/overview")).json()
        users = (await http.get("/v1/admin/users")).json()["users"]
        assert (await http.get("/v1/admin/series")).status_code == 200
        await run_command(config, "admin", "signout", "ada@example.com")
        assert (await http.get("/v1/admin/me")).status_code == 401

    assert (overview["users"]["total"], overview["users"]["with_email"]) == (1, 1)
    assert overview["server"]["store"] == store
    assert [(user["name"], user["email"]) for user in users] == [("bea", "bea@example.com")]


async def test_a_link_from_the_command_line_signs_in_to_a_running_server_on_sqlite(
    tmp_path: Path, start: Start
) -> None:
    await signs_in_with_a_link(tmp_path / "server", start, "sqlite")


@pytest.mark.postgres
async def test_a_link_from_the_command_line_signs_in_to_a_running_server_on_postgresql(
    tmp_path: Path, start: Start, postgres_url: str
) -> None:
    await signs_in_with_a_link(tmp_path / "server", start, "postgres", database_url=postgres_url)
