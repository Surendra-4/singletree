"""The CLI runs its own event loop, so these tests are plain functions that call `main`."""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from singletree import cli
from singletree.config import SandboxConfig, ServerConfig
from singletree.events import (
    ModelCompleted,
    RunCompleted,
    RunStarted,
    SessionConfig,
    Usage,
    UserMessage,
)
from singletree.protocols import EventStore
from singletree.runtime import Runtime
from singletree.sandbox import open_sandbox_provider
from singletree.store import open_store
from singletree.store.memory import MemoryStore

from .fakes import FakeSandboxes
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
        await store.resolve_api_key(secrets[0])
        return tenant.id, secrets

    tenant_id, secrets = asyncio.run(two_tenants_with_keys())
    keys = asyncio.run(store.list_api_keys(tenant_id))

    assert cli.main(["keys", "list", "--tenant", tenant_id]) == 0

    captured = capsys.readouterr()
    assert [line.split("\t") for line in captured.out.splitlines()] == [
        [
            key.id,
            key.label,
            f"{key.prefix}...",
            key.created_at.isoformat(timespec="seconds"),
            str(key.last_used_on or "never"),
        ]
        for key in keys
    ]
    assert [key.last_used_on for key in keys] == [datetime.now(UTC).date(), None]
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


def test_rotating_a_key_prints_a_new_one_and_ends_the_old(
    store: KeptOpenStore, capsys: pytest.CaptureFixture[str]
) -> None:
    async def a_key() -> tuple[str, str, str]:
        tenant = await store.create_tenant("acme")
        key, secret = await store.create_api_key(tenant.id, label="ci")
        return tenant.id, key.id, secret

    tenant_id, old_id, old_secret = asyncio.run(a_key())

    assert cli.main(["keys", "rotate", old_id]) == 0

    captured = capsys.readouterr()
    new_secret = captured.out.strip()
    (key,) = asyncio.run(store.list_api_keys(tenant_id))
    assert (key.tenant_id, key.label) == (tenant_id, "ci")
    assert key.id != old_id
    resolved = asyncio.run(store.resolve_api_key(new_secret))
    assert resolved is not None
    assert resolved.id == key.id
    assert asyncio.run(store.resolve_api_key(old_secret)) is None
    assert key.id in captured.err
    assert f"key {old_id} no longer works" in captured.err
    assert new_secret not in captured.err


def test_rotating_an_unknown_key_makes_none(
    store: KeptOpenStore, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["keys", "rotate", "key_mistyped"]) == 1

    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "singletree: there is no key key_mistyped\n")


def test_tenants_list_gives_the_ids_that_other_commands_ask_for(
    store: KeptOpenStore, capsys: pytest.CaptureFixture[str]
) -> None:
    for name in ("acme", "zeta"):
        cli.main(["tenants", "create", name])
    created = capsys.readouterr().out.split()

    assert cli.main(["tenants", "list"]) == 0

    tenants = asyncio.run(store.list_tenants())
    assert [tenant.id for tenant in tenants] == created
    assert [line.split("\t") for line in capsys.readouterr().out.splitlines()] == [
        [tenant.id, tenant.name, tenant.created_at.isoformat(timespec="seconds")]
        for tenant in tenants
    ]


@pytest.mark.parametrize(("answer", "code"), [("n\n", 1), ("", 1), ("\n", 1), ("y\n", 0)])
def test_deleting_a_tenant_asks_first(
    store: KeptOpenStore,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    answer: str,
    code: int,
) -> None:
    async def a_tenant() -> tuple[str, str]:
        tenant = await store.create_tenant("acme")
        await store.create_api_key(tenant.id)
        return tenant.id, (await store.create_session(tenant.id, SessionConfig())).id

    sandboxes = FakeSandboxes()
    monkeypatch.setattr(cli, "open_sandbox_provider", lambda config: sandboxes)
    monkeypatch.setattr("sys.stdin", io.StringIO(answer))
    tenant_id, session_id = asyncio.run(a_tenant())

    assert cli.main(["tenants", "delete", tenant_id]) == code

    said = capsys.readouterr().err
    named = f"tenant {tenant_id} (acme) and its usage, its sessions (1) with their files, and "
    assert f"This deletes {named}its keys (1). It cannot be undone." in said
    if code == 0:
        assert said.endswith(f"deleted {named}its keys (1)\n")
        assert sandboxes.destroyed == [session_id]
        assert asyncio.run(store.list_tenants()) == []
    else:
        assert said.endswith("nothing was deleted\n")
        assert sandboxes.destroyed == []
        assert len(asyncio.run(store.list_api_keys(tenant_id))) == 1


def test_deleting_an_unknown_tenant_fails_cleanly(
    store: KeptOpenStore, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["tenants", "delete", "ten_missing", "--yes"]) == 1

    assert capsys.readouterr().err == "singletree: there is no tenant ten_missing\n"


def test_deleting_a_tenant_leaves_nothing_of_it_in_the_database_or_on_disk(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root, url = tmp_path / "workspaces", f"sqlite:///{tmp_path / 'st.db'}"
    config = tmp_path / "singletree.toml"
    config.write_text(
        f'database_url = "{url}"\n[sandbox]\ndriver = "unsafe-process"\nroot = "{root}"\n'
    )

    async def two_tenants_at_work() -> list[tuple[str, str]]:
        store = await open_store(url)
        sandboxes = open_sandbox_provider(SandboxConfig(driver="unsafe-process", root=root))
        await store.migrate()
        made = []
        for name in ("gone", "kept"):
            tenant = await store.create_tenant(name)
            session = await store.create_session(tenant.id, SessionConfig())
            sandbox = await sandboxes.get(session.id, tenant.id)
            await sandbox.write_file("a.txt", b"x")
            assert await sandboxes.snapshot(session.id) is not None
            made.append((tenant.id, session.id))
        await sandboxes.close()
        await store.close()
        return made

    (gone, theirs), (kept, other) = asyncio.run(two_tenants_at_work())

    assert cli.main(["tenants", "delete", gone, "--yes", "--config", str(config)]) == 0

    assert "its sessions (1) with their files, and its keys (0)" in capsys.readouterr().err
    assert {path.name for path in root.iterdir() if path.name != ".snapshots"} == {other}
    assert {path.name for path in (root / ".snapshots").iterdir()} == {other}
    assert cli.main(["tenants", "list", "--config", str(config)]) == 0
    assert [line.split("\t")[0] for line in capsys.readouterr().out.splitlines()] == [kept]
    assert cli.main(["export", theirs, "--config", str(config)]) == 1


def test_usage_is_a_table_of_what_each_tenant_used(
    store: KeptOpenStore, capsys: pytest.CaptureFixture[str]
) -> None:
    async def two_tenants() -> list[str]:
        busy, quiet = await store.create_tenant("busy"), await store.create_tenant("quiet")
        session = await store.create_session(busy.id, SessionConfig())
        await store.append(
            session.id,
            [
                RunStarted(run_id="r"),
                ModelCompleted(call_id="c", usage=Usage(prompt_tokens=700, completion_tokens=20)),
                RunCompleted(run_id="r", status="stalled"),
            ],
        )
        return [busy.id, quiet.id]

    busy, quiet = asyncio.run(two_tenants())
    today = datetime.now(UTC).date()

    def table(*options: str) -> list[list[str]]:
        assert cli.main(["usage", *options]) == 0
        return [line.split("\t") for line in capsys.readouterr().out.splitlines()]

    heading, *rows = table()
    assert heading == [
        *("tenant", "name", "sessions", "runs", "completed", "failed", "cancelled", "stalled"),
        *("budget_exhausted", "prompt_tokens", "completion_tokens"),
    ]
    used = [busy, "busy", "1", "1", "0", "0", "0", "1", "0", "700", "20"]
    assert rows == [used, [quiet, "quiet", *["0"] * 9]]
    assert table("--tenant", busy)[1:] == [used]
    yesterday = str(today - timedelta(days=1))
    assert table("--tenant", busy, "--since", yesterday, "--until", str(today))[1:] == [used]
    assert table("--tenant", busy, "--until", yesterday)[1:] == [[busy, "busy", *["0"] * 9]]


def test_usage_of_an_unknown_tenant_or_day_is_an_error(
    store: KeptOpenStore, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["usage", "--tenant", "ten_missing"]) == 1
    assert capsys.readouterr().err == "singletree: there is no tenant ten_missing\n"

    with pytest.raises(SystemExit) as exit_:
        cli.main(["usage", "--since", "yesterday"])
    assert exit_.value.code == 2
    assert "'yesterday' is not a day written YYYY-MM-DD" in capsys.readouterr().err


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
