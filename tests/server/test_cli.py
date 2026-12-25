"""The CLI runs its own event loop, so these tests are plain functions that call `main`."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
from pathlib import Path

import pytest

from singletree import cli
from singletree.config import ServerConfig
from singletree.events import SessionConfig, UserMessage
from singletree.protocols import EventStore
from singletree.runtime import Runtime
from singletree.store.memory import MemoryStore

from .harness import make_runtime


class KeptOpenStore(MemoryStore):
    """One store shared by every CLI invocation of a test, as a database file would be."""

    def __init__(self) -> None:
        super().__init__()
        self.opened_with: list[str] = []
        self.closes = 0

    async def close(self) -> None:
        self.closes += 1


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> KeptOpenStore:
    shared = KeptOpenStore()

    async def open_store(url: str) -> EventStore:
        shared.opened_with.append(url)
        return shared

    monkeypatch.setattr(cli, "open_store", open_store)
    return shared


def test_create_a_tenant_then_a_key_then_revoke_it(
    store: KeptOpenStore, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["tenants", "create", "acme"]) == 0
    tenant_id = capsys.readouterr().out.strip()
    tenant = asyncio.run(store.get_tenant(tenant_id))
    assert tenant is not None
    assert tenant.name == "acme"

    assert cli.main(["keys", "create", "--tenant", tenant_id, "--label", "ci"]) == 0
    created = capsys.readouterr()
    secret = created.out.strip()
    key = asyncio.run(store.resolve_api_key(secret))
    assert key is not None
    assert (key.tenant_id, key.label) == (tenant_id, "ci")
    assert key.id in created.err
    assert secret not in created.err

    assert cli.main(["keys", "revoke", key.id]) == 0
    assert asyncio.run(store.resolve_api_key(secret)) is None
    assert store.closes == 3


def test_revoking_a_key_that_does_not_exist_says_so(
    store: KeptOpenStore, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["keys", "revoke", "key_mistyped"]) == 1

    captured = capsys.readouterr()
    assert captured.err == "singletree: there is no key key_mistyped\n"
    assert "no longer works" not in captured.err
    assert store.closes == 1


def test_keys_list_shows_what_tells_keys_apart_and_never_a_secret(
    store: KeptOpenStore, capsys: pytest.CaptureFixture[str]
) -> None:
    async def two_tenants_with_keys() -> tuple[str, list[str]]:
        tenant = await store.create_tenant("acme")
        other = await store.create_tenant("other")
        secrets = [(await store.create_api_key(tenant.id, label=label))[1] for label in ("ci", "")]
        await store.create_api_key(other.id, label="theirs")
        return tenant.id, secrets

    tenant_id, secrets = asyncio.run(two_tenants_with_keys())
    keys = asyncio.run(store.list_api_keys(tenant_id))

    assert cli.main(["keys", "list", "--tenant", tenant_id]) == 0

    captured = capsys.readouterr()
    assert [line.split("\t") for line in captured.out.splitlines()] == [
        [key.id, key.label, f"{key.prefix}...", key.created_at.isoformat(timespec="seconds")]
        for key in keys
    ]
    assert [key.label for key in keys] == ["ci", ""]
    assert not any(secret in captured.out + captured.err for secret in secrets)


def test_keys_list_for_an_unknown_tenant_fails_cleanly(
    store: KeptOpenStore, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["keys", "list", "--tenant", "ten_missing"]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "singletree: there is no tenant ten_missing\n"


def test_a_key_for_an_unknown_tenant_fails_cleanly(
    store: KeptOpenStore, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["keys", "create", "--tenant", "ten_missing"]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "singletree: there is no tenant ten_missing\n"
    assert store.closes == 1


def test_export_writes_the_log_as_json_lines(
    store: KeptOpenStore, capsys: pytest.CaptureFixture[str]
) -> None:
    async def a_session() -> str:
        tenant = await store.create_tenant("acme")
        events = [UserMessage(message_id="m1", text="hi")]
        return (await store.create_session(tenant.id, SessionConfig(), events=events)).id

    session_id = asyncio.run(a_session())

    assert cli.main(["export", session_id]) == 0

    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [(line["seq"], line["data"]["type"]) for line in lines] == [
        (1, "session.created"),
        (2, "user.message"),
    ]
    assert {line["session_id"] for line in lines} == {session_id}


def test_export_of_an_unknown_session_fails_cleanly(
    store: KeptOpenStore, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["export", "ses_missing"]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "singletree: there is no session ses_missing\n"


def test_commands_read_the_config_file_and_the_environment(
    store: KeptOpenStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from_flag = tmp_path / "flag.toml"
    from_flag.write_text('database_url = "sqlite:///flag.db"\n')
    from_env = tmp_path / "env.toml"
    from_env.write_text('database_url = "sqlite:///env.db"\n')

    cli.main(["tenants", "create", "a", "--config", str(from_flag)])
    monkeypatch.setenv("SINGLETREE_CONFIG", str(from_env))
    cli.main(["tenants", "create", "b"])
    monkeypatch.setenv("SINGLETREE_DATABASE_URL", "memory://")
    cli.main(["tenants", "create", "c"])

    assert store.opened_with == ["sqlite:///flag.db", "sqlite:///env.db", "memory://"]


def test_a_bad_config_is_an_error_message_not_a_traceback(
    store: KeptOpenStore, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["tenants", "create", "a", "--config", str(tmp_path / "none.toml")]) == 1

    assert capsys.readouterr().err.startswith("singletree: cannot read ")
    assert store.opened_with == []


@pytest.mark.parametrize("argv", [[], ["keys"], ["keys", "create"], ["frobnicate"]])
def test_incomplete_or_unknown_commands_are_usage_errors(
    argv: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exit_:
        cli.main(argv)

    assert exit_.value.code == 2
    assert "usage: singletree" in capsys.readouterr().err


class FakeServer:
    def __init__(self) -> None:
        self.served = False

    async def serve(self) -> None:
        self.served = True


def patch_serve(monkeypatch: pytest.MonkeyPatch) -> tuple[list[ServerConfig], FakeServer]:
    """Replace everything `serve` starts, keeping what it was asked to start."""
    configs: list[ServerConfig] = []
    server = FakeServer()

    async def build_runtime(config: ServerConfig) -> Runtime:
        configs.append(config)
        return make_runtime(config)

    monkeypatch.setattr(cli, "build_runtime", build_runtime)
    monkeypatch.setattr(cli, "build_server", lambda runtime: server)
    return configs, server


def test_serve_builds_the_runtime_from_the_config_and_serves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    configs, server = patch_serve(monkeypatch)
    path = tmp_path / "singletree.toml"
    path.write_text('database_url = "memory://"\nport = 9000\n')

    with caplog.at_level(logging.WARNING, logger="singletree.cli"):
        assert cli.main(["serve", "--config", str(path)]) == 0

    assert [(c.database_url, c.port) for c in configs] == [("memory://", 9000)]
    assert server.served
    assert [record for record in caplog.records if record.name == "singletree.cli"] == []


def test_serve_warns_when_an_open_server_listens_beyond_this_machine(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    patch_serve(monkeypatch)
    monkeypatch.setenv("SINGLETREE_AUTH", "none")
    monkeypatch.setenv("SINGLETREE_HOST", "0.0.0.0")

    with caplog.at_level(logging.WARNING, logger="singletree.cli"):
        assert cli.main(["serve"]) == 0

    assert "auth is 'none' and the server listens on 0.0.0.0" in caplog.text


def test_an_interrupt_exits_with_the_conventional_code(monkeypatch: pytest.MonkeyPatch) -> None:
    async def build_runtime(config: ServerConfig) -> Runtime:
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "build_runtime", build_runtime)

    assert cli.main(["serve"]) == 130


def test_a_command_group_is_one_function_in_the_list(monkeypatch: pytest.MonkeyPatch) -> None:
    """How `replay` and `bench` plug in: add subcommands, set `func`, return an exit code."""
    seen: list[str] = []

    def greet(args: argparse.Namespace) -> int:
        seen.append(args.name)
        return 3

    async def greet_later(args: argparse.Namespace) -> None:
        seen.append(f"later {args.name}")

    def add_greet_commands(subparsers: cli.Subparsers) -> None:
        for command, handler in (("greet", greet), ("greet-later", greet_later)):
            parser = subparsers.add_parser(command)
            parser.add_argument("name")
            parser.set_defaults(func=handler)

    monkeypatch.setattr(cli, "_COMMAND_GROUPS", (*cli._COMMAND_GROUPS, add_greet_commands))

    assert cli.main(["greet", "ada"]) == 3
    assert cli.main(["greet-later", "ada"]) == 0
    assert seen == ["ada", "later ada"]
