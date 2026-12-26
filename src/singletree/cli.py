"""The `singletree` command.

A command group is one function `add_<name>_commands(subparsers)` listed in `_COMMAND_GROUPS`.
It adds its subcommands and gives each one a handler with `parser.set_defaults(func=handler)`;
the handler takes the parsed arguments and returns an exit code or None, directly or as a
coroutine.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import os
import sys
from collections.abc import AsyncIterator, Callable, Coroutine, Sequence
from pathlib import Path

from singletree import __version__
from singletree.backup import describe, restore_backup, write_backup
from singletree.bench.cli import add_bench_commands
from singletree.logs import configure_logging
from singletree.protocols import EventStore, NotFound, SingletreeError
from singletree.replay import add_replay_commands
from singletree.runtime import build_runtime
from singletree.server import build_server
from singletree.server.transfer import export_lines
from singletree.settings import CONFIG_PATH_ENV, load_config
from singletree.smoke import add_smoke_commands
from singletree.store import open_store

logger = logging.getLogger(__name__)

type Subparsers = argparse._SubParsersAction[argparse.ArgumentParser]
type Handler = Callable[[argparse.Namespace], int | Coroutine[None, None, int | None] | None]

_LOOPBACK_HOSTS = ("127.0.0.1", "::1", "localhost")
_INTERRUPTED = 130


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    configure_logging()
    handler: Handler = args.func
    try:
        result = handler(args)
        code = asyncio.run(result) if isinstance(result, Coroutine) else result
    except NotFound as error:
        sys.stderr.write(f"singletree: there is no {error}\n")
        return 1
    except SingletreeError as error:
        sys.stderr.write(f"singletree: {error}\n")
        return 1
    except KeyboardInterrupt:
        return _INTERRUPTED
    return code or 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="singletree", description="An agent harness server for small open models."
    )
    parser.add_argument("--version", action="version", version=f"singletree {__version__}")
    subparsers = parser.add_subparsers(metavar="COMMAND", required=True)
    for add_commands in _COMMAND_GROUPS:
        add_commands(subparsers)
    return parser


def add_serve_commands(subparsers: Subparsers) -> None:
    parser = subparsers.add_parser("serve", help="run the server")
    _add_config_option(parser)
    parser.set_defaults(func=_serve)


def add_tenants_commands(subparsers: Subparsers) -> None:
    group = subparsers.add_parser("tenants", help="manage tenants")
    commands = group.add_subparsers(metavar="ACTION", required=True)
    create = commands.add_parser("create", help="create a tenant and print its id")
    create.add_argument("name", metavar="NAME")
    _add_config_option(create)
    create.set_defaults(func=_create_tenant)


def add_keys_commands(subparsers: Subparsers) -> None:
    group = subparsers.add_parser("keys", help="manage API keys")
    commands = group.add_subparsers(metavar="ACTION", required=True)
    create = commands.add_parser(
        "create", help="create an API key and print its secret, which is not shown again"
    )
    create.add_argument("--tenant", metavar="ID", required=True, help="the tenant the key is for")
    create.add_argument("--label", metavar="L", default="", help="a note to tell keys apart")
    _add_config_option(create)
    create.set_defaults(func=_create_key)
    listing = commands.add_parser(
        "list", help="print a tenant's keys: id, label, start of the secret, creation time"
    )
    listing.add_argument("--tenant", metavar="ID", required=True)
    _add_config_option(listing)
    listing.set_defaults(func=_list_keys)
    revoke = commands.add_parser("revoke", help="make an API key stop working")
    revoke.add_argument("key_id", metavar="ID")
    _add_config_option(revoke)
    revoke.set_defaults(func=_revoke_key)


def add_export_commands(subparsers: Subparsers) -> None:
    parser = subparsers.add_parser("export", help="write a session's log to stdout as JSON lines")
    parser.add_argument("session_id", metavar="SESSION_ID")
    _add_config_option(parser)
    parser.set_defaults(func=_export)


def add_backup_commands(subparsers: Subparsers) -> None:
    backup = subparsers.add_parser(
        "backup",
        help="copy the database and every session's files into a directory; the server may be "
        "running",
    )
    backup.add_argument("directory", metavar="DIR", type=Path, help="a new or an empty directory")
    _add_config_option(backup)
    backup.set_defaults(func=_backup)
    restore = subparsers.add_parser(
        "restore",
        help="put a backup into an empty database and sandbox root; the server must be stopped",
    )
    restore.add_argument("directory", metavar="DIR", type=Path, help="what `backup` wrote")
    restore.add_argument(
        "--replace", action="store_true", help="overwrite the data that is there now"
    )
    _add_config_option(restore)
    restore.set_defaults(func=_restore)


_COMMAND_GROUPS: tuple[Callable[[Subparsers], None], ...] = (
    add_serve_commands,
    add_tenants_commands,
    add_keys_commands,
    add_export_commands,
    add_backup_commands,
    add_replay_commands,
    add_bench_commands,
    add_smoke_commands,
)


def _add_config_option(parser: argparse.ArgumentParser) -> None:
    default = os.environ.get(CONFIG_PATH_ENV)
    parser.add_argument(
        "--config",
        metavar="PATH",
        type=Path,
        default=Path(default) if default else None,
        help=f"TOML configuration file (default: ${CONFIG_PATH_ENV}, else built-in defaults)",
    )


async def _serve(args: argparse.Namespace) -> None:
    config = load_config(args.config)
    configure_logging(config.log_level, config.log_format)
    if config.auth == "none" and config.host not in _LOOPBACK_HOSTS:
        logger.warning(
            "auth is 'none' and the server listens on %s: anyone who can reach it can run "
            "commands in its sandboxes",
            config.host,
        )
    runtime = await build_runtime(config)
    await build_server(runtime).serve()


@contextlib.asynccontextmanager
async def _open_store(args: argparse.Namespace) -> AsyncIterator[EventStore]:
    config = load_config(args.config)
    store = await open_store(config.database_url)
    try:
        await store.migrate()
        yield store
    finally:
        await store.close()


async def _create_tenant(args: argparse.Namespace) -> None:
    async with _open_store(args) as store:
        tenant = await store.create_tenant(args.name)
    sys.stdout.write(f"{tenant.id}\n")


async def _create_key(args: argparse.Namespace) -> None:
    """The secret alone goes to stdout, so `KEY=$(singletree keys create ...)` captures it."""
    async with _open_store(args) as store:
        key, secret = await store.create_api_key(args.tenant, label=args.label)
    sys.stderr.write(f"created key {key.id}; its secret is shown only this once:\n")
    sys.stdout.write(f"{secret}\n")


async def _list_keys(args: argparse.Namespace) -> None:
    """One key per line, tab-separated. The start of a secret is all that is stored of it."""
    async with _open_store(args) as store:
        if await store.get_tenant(args.tenant) is None:
            raise NotFound(f"tenant {args.tenant}")
        keys = await store.list_api_keys(args.tenant)
    for key in keys:
        created = key.created_at.isoformat(timespec="seconds")
        sys.stdout.write(f"{key.id}\t{key.label}\t{key.prefix}...\t{created}\n")


async def _revoke_key(args: argparse.Namespace) -> None:
    """An id that names no key is an error (`main` reports it): saying "no longer works" for a
    mistyped id would leave the real key working."""
    async with _open_store(args) as store:
        await store.revoke_api_key(args.key_id)
    sys.stderr.write(f"key {args.key_id} no longer works\n")


async def _export(args: argparse.Namespace) -> None:
    async with _open_store(args) as store:
        if await store.get_session(args.session_id) is None:
            raise NotFound(f"session {args.session_id}")
        async for line in export_lines(store, args.session_id):
            sys.stdout.write(line)


def _backup(args: argparse.Namespace) -> None:
    manifest = write_backup(load_config(args.config), args.directory)
    sys.stdout.write(f"backed up to {args.directory}\n{describe(manifest)}\n")


def _restore(args: argparse.Namespace) -> None:
    manifest = restore_backup(load_config(args.config), args.directory, replace=args.replace)
    made_at = manifest.created_at.isoformat(timespec="seconds")
    sys.stdout.write(f"restored the backup of {made_at}\n{describe(manifest)}\n")
