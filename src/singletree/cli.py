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
from datetime import date
from pathlib import Path

from singletree import __version__
from singletree.backup import describe, restore_backup, write_backup
from singletree.bench.cli import add_bench_commands
from singletree.config import ServerConfig
from singletree.deletion import delete_tenant
from singletree.emails import compared, is_email
from singletree.logs import configure_logging
from singletree.mcpclient.report import report_servers
from singletree.protocols import EventStore, NotFound, SingletreeError, TenantUsage
from singletree.replay import add_replay_commands
from singletree.runtime import build_runtime
from singletree.sandbox import open_sandbox_provider
from singletree.server import build_server
from singletree.server.hostcheck import EVERY_ADDRESS
from singletree.server.oidc import client_secret
from singletree.server.transfer import export_lines
from singletree.settings import CONFIG_PATH_ENV, load_config
from singletree.smoke import add_smoke_commands
from singletree.store import open_store
from singletree.tools import builtin_registry
from singletree.tools.web import add_web_tools
from singletree.web.fetch import WebClient

logger = logging.getLogger(__name__)

type Subparsers = argparse._SubParsersAction[argparse.ArgumentParser]
type Handler = Callable[[argparse.Namespace], int | Coroutine[None, None, int | None] | None]

_LOOPBACK_HOSTS = ("127.0.0.1", "::1", "localhost")
_LINK_MINUTES = 15
_MOST_LINK_MINUTES = 1440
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
    create.add_argument("--email", type=_email, help="shown with the name on the admin page")
    _add_config_option(create)
    create.set_defaults(func=_create_tenant)
    listing = commands.add_parser("list", help="print every tenant: id, name, creation time, email")
    _add_config_option(listing)
    listing.set_defaults(func=_list_tenants)
    email = commands.add_parser("email", help="set a tenant's email, or clear it")
    email.add_argument("tenant_id", metavar="ID")
    email.add_argument(
        "email", metavar="EMAIL", nargs="?", type=_email, help="left out, the email is cleared"
    )
    _add_config_option(email)
    email.set_defaults(func=_set_email)
    delete = commands.add_parser(
        "delete", help="delete a tenant with its keys, its sessions and their files"
    )
    delete.add_argument("tenant_id", metavar="ID")
    delete.add_argument("--yes", action="store_true", help="do not ask first")
    _add_config_option(delete)
    delete.set_defaults(func=_delete_tenant)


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
        "list",
        help="print a tenant's keys: id, label, start of the secret, creation time, last day used",
    )
    listing.add_argument("--tenant", metavar="ID", required=True)
    _add_config_option(listing)
    listing.set_defaults(func=_list_keys)
    revoke = commands.add_parser("revoke", help="make an API key stop working")
    revoke.add_argument("key_id", metavar="ID")
    _add_config_option(revoke)
    revoke.set_defaults(func=_revoke_key)
    rotate = commands.add_parser(
        "rotate", help="replace an API key: print the secret of a new one and revoke the old"
    )
    rotate.add_argument("key_id", metavar="ID")
    _add_config_option(rotate)
    rotate.set_defaults(func=_rotate_key)


def add_usage_commands(subparsers: Subparsers) -> None:
    parser = subparsers.add_parser(
        "usage", help="print what each tenant used: sessions, runs by outcome, tokens"
    )
    parser.add_argument("--tenant", metavar="ID", help="only this tenant")
    days = "a day in UTC, as YYYY-MM-DD"
    parser.add_argument(
        "--since", metavar="DAY", type=_day, default=date.min, help=f"from this day on ({days})"
    )
    parser.add_argument(
        "--until", metavar="DAY", type=_day, default=date.max, help="up to and including this day"
    )
    _add_config_option(parser)
    parser.set_defaults(func=_usage)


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


def add_admin_commands(subparsers: Subparsers) -> None:
    group = subparsers.add_parser("admin", help="who is signed in to the admin page, and how")
    commands = group.add_subparsers(metavar="ACTION", required=True)
    link = commands.add_parser(
        "link", help="print a link that signs an address of admin.emails in, once"
    )
    link.add_argument("email", metavar="EMAIL")
    link.add_argument(
        "--minutes",
        metavar="N",
        type=_minutes,
        default=_LINK_MINUTES,
        help=f"how long the link works, at most {_MOST_LINK_MINUTES} (default: {_LINK_MINUTES})",
    )
    link.add_argument(
        "--url",
        metavar="BASE",
        help="where a browser reaches the server, such as https://singletree.example.com "
        "(default: the host and port of the configuration)",
    )
    _add_config_option(link)
    link.set_defaults(func=_admin_link)
    sessions = commands.add_parser(
        "sessions", help="print who is signed in: email, since when, until when"
    )
    _add_config_option(sessions)
    sessions.set_defaults(func=_admin_sessions)
    signout = commands.add_parser("signout", help="end an address's sessions and unused links")
    signout.add_argument("email", metavar="EMAIL")
    _add_config_option(signout)
    signout.set_defaults(func=_admin_signout)


def add_mcp_commands(subparsers: Subparsers) -> None:
    group = subparsers.add_parser("mcp", help="the MCP servers of the configuration")
    commands = group.add_subparsers(metavar="ACTION", required=True)
    listing = commands.add_parser(
        "list",
        help="connect to each server and print its tools, which are offered and which are left "
        "out, what each offered one tells the model and adds to the prompt, and the hash to pin",
    )
    listing.add_argument(
        "--schemas", action="store_true", help="print each offered tool's argument schema too"
    )
    _add_config_option(listing)
    listing.set_defaults(func=_list_mcp)


def add_signins_commands(subparsers: Subparsers) -> None:
    group = subparsers.add_parser("signins", help="who is signed in through the identity provider")
    commands = group.add_subparsers(metavar="ACTION", required=True)
    listing = commands.add_parser(
        "list", help="print every signed-in browser: email, tenant id, since when, until when"
    )
    _add_config_option(listing)
    listing.set_defaults(func=_list_signins)
    end = commands.add_parser("end", help="sign an address out of every browser")
    end.add_argument("email", metavar="EMAIL")
    _add_config_option(end)
    end.set_defaults(func=_end_signins)


_COMMAND_GROUPS: tuple[Callable[[Subparsers], None], ...] = (
    add_serve_commands,
    add_tenants_commands,
    add_keys_commands,
    add_admin_commands,
    add_mcp_commands,
    add_signins_commands,
    add_usage_commands,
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
    if config.auth == "oidc" and config.role != "worker":
        client_secret(config.oidc)  # a missing one ends the start before anything is opened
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


def _email(text: str) -> str:
    address = text.strip()
    if not is_email(address):
        raise argparse.ArgumentTypeError(f"{text!r} is not an email address")
    return address


def _minutes(text: str) -> int:
    if not (text.isdecimal() and 1 <= int(text) <= _MOST_LINK_MINUTES):
        raise argparse.ArgumentTypeError(f"{text!r} is not from 1 to {_MOST_LINK_MINUTES}")
    return int(text)


async def _create_tenant(args: argparse.Namespace) -> None:
    async with _open_store(args) as store:
        tenant = await store.create_tenant(args.name, email=args.email)
    sys.stdout.write(f"{tenant.id}\n")


async def _set_email(args: argparse.Namespace) -> None:
    async with _open_store(args) as store:
        await store.set_tenant_email(args.tenant_id, args.email)
    done = "has no email now" if args.email is None else f"has the email {args.email}"
    sys.stderr.write(f"tenant {args.tenant_id} {done}\n")


async def _list_tenants(args: argparse.Namespace) -> None:
    """One tenant per line, tab-separated."""
    async with _open_store(args) as store:
        tenants = await store.list_tenants()
    for tenant in tenants:
        created = tenant.created_at.isoformat(timespec="seconds")
        sys.stdout.write(f"{tenant.id}\t{tenant.name}\t{created}\t{tenant.email or ''}\n")


async def _delete_tenant(args: argparse.Namespace) -> int:
    """If it fails half way, for a Docker daemon that does not answer, say, the same command
    goes on from there."""
    async with _open_store(args) as store:
        tenant = await store.get_tenant(args.tenant_id)
        if tenant is None:
            raise NotFound(f"tenant {args.tenant_id}")
        if not args.yes:
            sessions = await store.count_sessions(tenant.id)
            keys = len(await store.list_api_keys(tenant.id))
            sys.stderr.write(
                f"This deletes tenant {tenant.id} ({tenant.name}) and its usage, its sessions "
                f"({sessions}) with their files, and its keys ({keys}). It cannot be undone.\n"
                "Go on? [y/N] "
            )
            sys.stderr.flush()
            answer = await asyncio.to_thread(sys.stdin.readline)
            if answer.strip().lower() not in ("y", "yes"):
                sys.stderr.write("nothing was deleted\n")
                return 1
        sandboxes = open_sandbox_provider(load_config(args.config).sandbox)
        try:
            deleted = await delete_tenant(store, sandboxes, tenant.id)
        finally:
            await sandboxes.close()
    sys.stderr.write(
        f"deleted tenant {tenant.id} ({tenant.name}) and its usage, its sessions "
        f"({deleted.sessions}) with their files, and its keys ({deleted.keys})\n"
    )
    return 0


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
        used = key.last_used_on or "never"
        sys.stdout.write(f"{key.id}\t{key.label}\t{key.prefix}...\t{created}\t{used}\n")


async def _revoke_key(args: argparse.Namespace) -> None:
    """An id that names no key is an error (`main` reports it): saying "no longer works" for a
    mistyped id would leave the real key working."""
    async with _open_store(args) as store:
        await store.revoke_api_key(args.key_id)
    sys.stderr.write(f"key {args.key_id} no longer works\n")


async def _rotate_key(args: argparse.Namespace) -> None:
    """The new key is printed before the old one is revoked: whatever goes wrong in between,
    one of them works and is known."""
    async with _open_store(args) as store:
        old = await store.get_api_key(args.key_id)
        if old is None:
            raise NotFound(f"key {args.key_id}")
        key, secret = await store.create_api_key(old.tenant_id, label=old.label)
        sys.stderr.write(f"created key {key.id}; its secret is shown only this once:\n")
        sys.stdout.write(f"{secret}\n")
        sys.stdout.flush()
        await store.revoke_api_key(old.id)
    sys.stderr.write(f"key {old.id} no longer works\n")


async def _admin_link(args: argparse.Namespace) -> None:
    """The link alone goes to stdout, like a new key's secret."""
    config = load_config(args.config)
    email = compared(args.email)
    if email not in config.admin.emails:
        off = "" if config.admin.emails else ", which is empty: the admin page is off"
        raise SingletreeError(f"{args.email} is not in admin.emails{off}")
    async with _open_store(args) as store:
        code, expires_at = await store.create_admin_code(email, ttl_s=args.minutes * 60)
    base = (args.url or _own_url(config)).rstrip("/")
    sys.stderr.write(
        f"this link signs in as {email}; it works once, until {expires_at:%Y-%m-%d %H:%M} UTC:\n"
    )
    sys.stdout.write(f"{base}/admin#code={code}\n")


def _own_url(config: ServerConfig) -> str:
    """Where a browser on this machine reaches the server."""
    host = "127.0.0.1" if config.host in EVERY_ADDRESS else config.host
    return f"http://[{host}]:{config.port}" if ":" in host else f"http://{host}:{config.port}"


async def _admin_sessions(args: argparse.Namespace) -> None:
    """One signed-in browser per line, tab-separated. A session of an address that is no longer
    listed has ended."""
    listed = load_config(args.config).admin.emails
    async with _open_store(args) as store:
        sessions = await store.list_admin_sessions()
    for session in sessions:
        if session.email in listed:
            since = session.created_at.isoformat(timespec="seconds")
            until = session.expires_at.isoformat(timespec="seconds")
            sys.stdout.write(f"{session.email}\t{since}\t{until}\n")


async def _admin_signout(args: argparse.Namespace) -> None:
    """Also for an address that is no longer listed. A browser signed in through the identity
    provider could start a new session at once, so those sign-ins end as well."""
    email = compared(args.email)
    async with _open_store(args) as store:
        sessions, codes = await store.delete_admin_signins(email)
        signins = await store.delete_browser_sessions(email=email)
    also = f", and signed it out of {signins} browser(s)" if signins else ""
    sys.stderr.write(f"ended {sessions} session(s) and {codes} unused link(s) of {email}{also}\n")


async def _list_signins(args: argparse.Namespace) -> None:
    """One signed-in browser per line, tab-separated. A session of an address that is no longer
    let in has ended."""
    oidc = load_config(args.config).oidc
    async with _open_store(args) as store:
        sessions = await store.list_browser_sessions()
    for session in sessions:
        if oidc.refusal(session.email, verified=session.verified) is None:
            since = session.created_at.isoformat(timespec="seconds")
            until = session.expires_at.isoformat(timespec="seconds")
            sys.stdout.write(f"{session.email}\t{session.tenant_id}\t{since}\t{until}\n")


async def _end_signins(args: argparse.Namespace) -> None:
    email = compared(args.email)
    async with _open_store(args) as store:
        ended = await store.delete_browser_sessions(email=email)
    sys.stderr.write(f"signed {email} out of {ended} browser(s)\n")


async def _list_mcp(args: argparse.Namespace) -> int:
    """Exit code 1 when a server does not answer, differs from its pin or has a tool whose
    name is taken."""
    config = load_config(args.config)
    tools = builtin_registry()
    add_web_tools(tools, WebClient(config.web))  # a server's tool can take a name of theirs
    text, well = await report_servers(
        config.mcp, taken=lambda name: tools.get(name) is not None, schemas=args.schemas
    )
    sys.stdout.write(text)
    return 0 if well else 1


async def _usage(args: argparse.Namespace) -> None:
    """A heading and one line per tenant, tab-separated. The outcomes are those of the runs that
    have ended, so with runs still open they add up to less than `runs`."""
    async with _open_store(args) as store:
        if args.tenant is None:
            tenants = await store.list_tenants()
        else:
            tenant = await store.get_tenant(args.tenant)
            if tenant is None:
                raise NotFound(f"tenant {args.tenant}")
            tenants = [tenant]
        used = [
            await store.read_usage(tenant.id, since=args.since, until=args.until)
            for tenant in tenants
        ]
    sys.stdout.write("\t".join(("tenant", "name", *TenantUsage.model_fields)) + "\n")
    for tenant, usage in zip(tenants, used, strict=True):
        numbers = (str(number) for number in usage.model_dump().values())
        sys.stdout.write("\t".join((tenant.id, tenant.name, *numbers)) + "\n")


def _day(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a day written YYYY-MM-DD") from None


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
