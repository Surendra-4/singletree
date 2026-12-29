"""A backup put back is the deployment it was made of, and a restore that cannot be is refused
or leaves everything as it was."""

from __future__ import annotations

import asyncio
import errno
import json
import os
import random
import re
import shutil
import sqlite3
import stat
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from types import ModuleType
from typing import Any, NamedTuple

import pytest

from singletree.backup import BackupError, Manifest, archive, restore_backup, write_backup
from singletree.backup import files as files_backup
from singletree.backup import postgres as postgres_backup
from singletree.bus import open_bus
from singletree.events import SessionConfig, SessionCreated, UserMessage, WorkspaceSnapshotted
from singletree.protocols import EventStore, PendingSignIn
from singletree.sandbox.process import ProcessSandboxProvider
from singletree.store import postgres as postgres_store
from singletree.store import sqlite as sqlite_store
from singletree.store.keys import hash_secret
from singletree.store.migrations import Migration, load_migrations

from .conftest import Deployment

SECRET_TEXT = "burn after reading"


class Filled(NamedTuple):
    tenant_id: str
    secret: str
    session_id: str
    fork_id: str


def fill(deployment: Deployment) -> Filled:
    """A tenant with a key, a session with a recorded workspace, and a fork of it."""
    sandboxes = ProcessSandboxProvider(deployment.config.sandbox)

    async def work(store: EventStore) -> Filled:
        # A name with all that COPY has to escape.
        tenant = await store.create_tenant('Åcme\t"\\N"\n', email="ada@example.com")
        _, secret = await store.create_api_key(tenant.id, label="ci")
        session = await store.create_session(tenant.id, SessionConfig(), title="first")
        box = await sandboxes.get(session.id, tenant.id)
        await box.write_file("notes.txt", b"version 1\n")
        snapshot_id = await sandboxes.snapshot(session.id)
        events = [
            UserMessage(message_id="m1", text='{"a": "\\n"}\nline two \\. 日本'),
            WorkspaceSnapshotted(snapshot_id=snapshot_id, files_changed=1),
        ]
        await store.append(session.id, events, wake=True, dedupe_key="m1")
        fork = await store.create_session(
            tenant.id, SessionConfig(), parent_id=session.id, forked_at_seq=3, events=events
        )
        await sandboxes.clone(session.id, snapshot_id, fork.id, tenant.id)
        await box.write_file("notes.txt", b"version 2\n")
        return Filled(tenant.id, secret, session.id, fork.id)

    return deployment.use(work)


def rows(deployment: Deployment) -> dict[str, list[str]]:
    """The rows of every table but the one that says when each migration ran here."""
    found = deployment.rows()
    del found["schema_migrations"]
    return found


def files(root: Path) -> dict[str, tuple[int, bytes | str | None]]:
    """Every entry under the root with its mode and content. Of a snapshot store that is what it
    has recorded: its index is a cache that a backup leaves out."""
    found: dict[str, tuple[int, bytes | str | None]] = {}
    for path in sorted(root.rglob("*")):
        mode = path.lstat().st_mode
        content = os.readlink(path) if path.is_symlink() else None
        if ".snapshots" not in path.parts or path.parent.name in ("blobs", "manifests"):
            found[str(path.relative_to(root))] = (
                stat.S_IMODE(mode),
                path.read_bytes() if stat.S_ISREG(mode) else content,
            )
    return found


def older_build(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make this the build before the newest migration was added."""

    def without_the_newest(backend: str) -> list[Migration]:
        return load_migrations(backend)[:-1]

    for module in (sqlite_store, postgres_store, postgres_backup, archive):
        monkeypatch.setattr(module, "load_migrations", without_the_newest)


def fill_as_an_older_build(deployment: Deployment) -> None:
    """Migrate to the schema of `older_build` and add rows as any version would have. The store
    of this build may already need what the newest migration adds."""

    async def only_migrate(store: EventStore) -> None:
        pass

    deployment.use(only_migrate)
    now = "0" if is_sqlite(deployment) else "now()"
    config = SessionConfig()
    created = SessionCreated(config=config)
    deployment.execute(f"""
        INSERT INTO tenants (id, name, created_at) VALUES ('ten_1', 'acme', {now});
        INSERT INTO api_keys (id, tenant_id, label, prefix, secret_hash, created_at)
        VALUES ('key_1', 'ten_1', 'ci', 'st_old', '{hash_secret("st_old")}', {now});
        INSERT INTO sessions (id, tenant_id, title, config, head_seq, created_at, updated_at)
        VALUES ('ses_1', 'ten_1', 'old', '{config.model_dump_json()}', 1, {now}, {now});
        INSERT INTO events (session_id, seq, ts, data)
        VALUES ('ses_1', 1, {now}, '{created.model_dump_json()}');
    """)


def is_sqlite(deployment: Deployment) -> bool:
    return deployment.config.database_url.startswith("sqlite")


def newest(deployment: Deployment) -> int:
    return load_migrations("sqlite" if is_sqlite(deployment) else "postgres")[-1].version


def test_a_restore_after_a_wipe_gives_back_every_row_and_every_file(
    deployment: Deployment, tmp_path: Path
) -> None:
    filled = fill(deployment)
    deployment.use(
        lambda store: store.add_note(
            filled.tenant_id, "kept", written_by="model", session_id=filled.session_id, limit=1
        )
    )
    rows_before, files_before = rows(deployment), files(deployment.root)

    made = write_backup(deployment.config, tmp_path / "backup")
    deployment.wipe()
    restored = restore_backup(deployment.config, tmp_path / "backup")

    assert restored == made
    assert made.tables["notes"] == 1
    assert rows(deployment) == rows_before
    assert files(deployment.root) == files_before

    async def key_works(store: EventStore) -> bool:
        tenant = await store.get_tenant(filled.tenant_id)
        assert tenant is not None
        assert tenant.email == "ada@example.com"
        key = await store.resolve_api_key(filled.secret)
        return key is not None and key.tenant_id == filled.tenant_id

    assert deployment.use(key_works)


ADMIN = "grace@example.com"  # in no tenant's row


def test_a_restore_brings_back_no_sign_in_to_the_admin_page(
    deployment: Deployment, tmp_path: Path
) -> None:
    async def sign_in(store: EventStore) -> tuple[str, str]:
        """A session, and a link that has not been used."""
        used, _ = await store.create_admin_code(ADMIN, ttl_s=900)
        redeemed = await store.redeem_admin_code(used, emails=(ADMIN,), session_s=3600)
        assert redeemed is not None
        unused, _ = await store.create_admin_code(ADMIN, ttl_s=900)
        return redeemed[1], unused

    def nobody_is_signed_in(*secrets: tuple[str, str]) -> None:
        async def check(store: EventStore) -> None:
            for token, code in secrets:
                assert await store.get_admin_session(token) is None
                assert await store.redeem_admin_code(code, emails=(ADMIN,), session_s=60) is None
            assert await store.list_admin_sessions() == []

        deployment.use(check)

    fill(deployment)
    before = deployment.use(sign_in)

    made = write_backup(deployment.config, tmp_path / "backup")

    assert not {"admin_codes", "admin_sessions"} & made.tables.keys()
    held = [path for path in (tmp_path / "backup").rglob("*") if path.is_file()]
    for secret in (ADMIN, *(hash_secret(value) for value in before)):
        assert not any(secret.encode() in path.read_bytes() for path in held)

    later = deployment.use(sign_in)
    restore_backup(deployment.config, tmp_path / "backup", replace=True)
    nobody_is_signed_in(before, later)

    # On a new machine a link may have been made before the restore: that is no data.
    deployment.wipe()
    early = deployment.use(sign_in)
    restore_backup(deployment.config, tmp_path / "backup")
    nobody_is_signed_in(before, early)


def test_a_restore_brings_back_no_sign_in_through_an_identity_provider(
    deployment: Deployment, tmp_path: Path
) -> None:
    pending = PendingSignIn(nonce="a-nonce", verifier="a-verifier", return_to="/")

    async def sign_in(store: EventStore) -> tuple[str, str]:
        """A signed-in browser, and a sign-in that is at the provider."""
        tenant = await store.tenant_for_email(ADMIN, name="Grace")
        _, token = await store.create_browser_session(
            tenant.id, email=ADMIN, name="Grace", verified=True, session_s=3600
        )
        return token, await store.create_pending_sign_in(pending, browser="b", ttl_s=600)

    fill(deployment)
    token, state = deployment.use(sign_in)

    made = write_backup(deployment.config, tmp_path / "backup")

    assert not {"signin_states", "browser_sessions"} & made.tables.keys()
    held = [path for path in (tmp_path / "backup").rglob("*") if path.is_file()]
    for secret in (hash_secret(token), hash_secret(state), "a-verifier"):
        assert not any(secret.encode() in path.read_bytes() for path in held)

    restore_backup(deployment.config, tmp_path / "backup", replace=True)

    async def check(store: EventStore) -> None:
        assert await store.get_browser_session(token) is None
        assert await store.redeem_pending_sign_in(state, browser="b") is None
        assert await store.list_browser_sessions() == []

    deployment.use(check)


def test_a_backup_says_what_it_is_and_is_for_its_owner_alone(
    deployment: Deployment, tmp_path: Path
) -> None:
    fill(deployment)

    made = write_backup(deployment.config, tmp_path / "backup")

    assert Manifest.model_validate_json((tmp_path / "backup/backup.json").read_bytes()) == made
    assert made.schema_version == newest(deployment)
    # In PostgreSQL `bus_inflight` holds nothing a crash may not lose, so it is not kept.
    kept = {table: len(found) for table, found in rows(deployment).items()}
    for table in ("bus_inflight", "admin_codes", "admin_sessions"):
        kept.pop(table, None)
    for table in ("signin_states", "browser_sessions"):
        kept.pop(table, None)
    assert made.tables == kept
    assert (made.tables["tenants"], made.tables["sessions"], made.tables["events"]) == (1, 2, 6)
    # Of each session: the file, its recorded content and the manifest of that record.
    assert (made.files, made.left_out, made.deleted_meanwhile) == (6, {}, ())
    for directory in ("backup", "backup/database", "backup/files"):
        assert stat.S_IMODE((tmp_path / directory).stat().st_mode) == 0o700


def test_a_restore_overwrites_data_only_when_told_to(
    deployment: Deployment, tmp_path: Path
) -> None:
    fill(deployment)
    write_backup(deployment.config, tmp_path / "backup")
    rows_then, files_then = rows(deployment), files(deployment.root)
    fill(deployment)
    rows_now, files_now = rows(deployment), files(deployment.root)

    with pytest.raises(BackupError, match=r"already holds data.*--replace"):
        restore_backup(deployment.config, tmp_path / "backup")
    assert (rows(deployment), files(deployment.root)) == (rows_now, files_now)

    restore_backup(deployment.config, tmp_path / "backup", replace=True)
    assert (rows(deployment), files(deployment.root)) == (rows_then, files_then)


def test_files_of_sessions_count_as_data_too(deployment: Deployment, tmp_path: Path) -> None:
    fill(deployment)
    write_backup(deployment.config, tmp_path / "backup")
    deployment.drop_database()

    with pytest.raises(BackupError, match=r"holds the files of 2 session\(s\).*--replace"):
        restore_backup(deployment.config, tmp_path / "backup")


@pytest.mark.parametrize("replace", [True, False], ids=["over data", "into an empty database"])
def test_nothing_is_restored_under_a_running_server(
    deployment: Deployment, tmp_path: Path, replace: bool
) -> None:
    fill(deployment)
    write_backup(deployment.config, tmp_path / "backup")
    if not replace:
        deployment.wipe()  # a new machine, where the server was started first

    async def restore_meanwhile(store: EventStore) -> dict[str, list[str]]:
        before = await asyncio.to_thread(rows, deployment)
        bus = await open_bus(deployment.config.database_url)  # as a server has it
        try:
            with pytest.raises(BackupError, match=r"[Ss]top (it|the server) before restoring"):
                await asyncio.to_thread(
                    restore_backup, deployment.config, tmp_path / "backup", replace=replace
                )
        finally:
            await bus.close()
        return before

    before = deployment.use(restore_meanwhile)

    assert rows(deployment) == before
    assert any(before.values()) == replace
    assert deployment.root.exists() == replace


def test_a_backup_of_an_older_schema_is_brought_up_to_this_build(
    deployment: Deployment, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as patched:
        older_build(patched)
        fill_as_an_older_build(deployment)
        made = write_backup(deployment.config, tmp_path / "backup")
    assert made.schema_version == newest(deployment) - 1
    deployment.wipe()

    restore_backup(deployment.config, tmp_path / "backup")

    assert len(deployment.rows()["schema_migrations"]) == newest(deployment)

    async def check(store: EventStore) -> None:
        key = await store.resolve_api_key("st_old")
        assert key is not None
        assert key.tenant_id == "ten_1"
        assert [event.data for event in await store.read("ses_1")] == [
            SessionCreated(config=SessionConfig())
        ]

    deployment.use(check)


def test_a_backup_of_a_newer_schema_is_refused(
    deployment: Deployment, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fill(deployment)
    write_backup(deployment.config, tmp_path / "backup")
    before = rows(deployment)

    with monkeypatch.context() as patched:
        older_build(patched)
        with pytest.raises(BackupError, match=r"schema version \d+.* up to \d+.*a newer build"):
            restore_backup(deployment.config, tmp_path / "backup", replace=True)

    assert rows(deployment) == before


def test_going_back_to_an_older_build_with_a_backup_from_before_the_upgrade(
    deployment: Deployment, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as patched:
        older_build(patched)
        fill_as_an_older_build(deployment)
        before = rows(deployment)
        write_backup(deployment.config, tmp_path / "backup")
    deployment.use(lambda store: store.create_tenant("made by the new build"))

    older_build(monkeypatch)
    if not is_sqlite(deployment):
        # The old build cannot tell the new one's tables from someone else's.
        with pytest.raises(BackupError, match="new, empty database"):
            restore_backup(deployment.config, tmp_path / "backup", replace=True)
        deployment.drop_database()
    restore_backup(deployment.config, tmp_path / "backup", replace=True)

    assert rows(deployment) == before


@pytest.mark.parametrize("damage", ["database", "file", "unfinished"])
def test_a_damaged_backup_leaves_everything_as_it_was(
    deployment: Deployment, tmp_path: Path, damage: str
) -> None:
    fill(deployment)
    backup = tmp_path / "backup"
    write_backup(deployment.config, backup)
    fill(deployment)
    before = rows(deployment), files(deployment.root)
    if damage == "database":
        largest = max((backup / "database").iterdir(), key=lambda path: path.stat().st_size)
        lines = largest.read_bytes()
        largest.write_bytes(lines[: len(lines) // 2 + 1])
    elif damage == "file":
        next((backup / "files" / ".snapshots").rglob("blobs/*")).unlink()
    else:
        (backup / "backup.json").unlink()

    with pytest.raises(BackupError):
        restore_backup(deployment.config, backup, replace=True)

    assert (rows(deployment), files(deployment.root)) == before
    assert list(deployment.root.glob(".restoring-*")) == []


def test_a_session_deleted_while_the_backup_is_made_stays_deleted(
    deployment: Deployment, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    filled = fill(deployment)
    copy_sessions = archive.copy_sessions

    def delete_then_copy(*arguments: object) -> object:
        deployment.use(lambda store: store.delete_session(filled.session_id))
        for blob in (deployment.root / ".snapshots" / filled.session_id / "blobs").iterdir():
            blob.unlink()  # its files are half gone when they are copied
        return copy_sessions(*arguments)

    monkeypatch.setattr(archive, "copy_sessions", delete_then_copy)
    made = write_backup(deployment.config, tmp_path / "backup")
    monkeypatch.undo()
    deployment.wipe()

    restore_backup(deployment.config, tmp_path / "backup")

    assert made.deleted_meanwhile == (filled.session_id,)
    assert not (deployment.root / filled.session_id).exists()
    assert_only_the_fork_is_there(deployment, filled)


def assert_only_the_fork_is_there(deployment: Deployment, filled: Filled) -> None:
    async def what_is_there(store: EventStore) -> list[str]:
        assert (await store.read(filled.fork_id))[-1].seq == 3
        return [session.id for session in await store.list_sessions(filled.tenant_id)]

    assert deployment.use(what_is_there) == [filled.fork_id]


@pytest.mark.parametrize(
    ("module", "name", "after"),
    [(os, "listdir", False), (os, "listdir", True), (files_backup, "_copy_children", True)],
    ids=["before they are listed", "before they are opened", "while they are copied"],
)
def test_a_session_whose_files_vanish_under_the_copy_costs_no_other_session(
    deployment: Deployment,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    module: ModuleType,
    name: str,
    after: bool,
) -> None:
    """A deletion takes the files first. Here the row is still there when the backup ends."""
    filled = fill(deployment)
    recorded = deployment.root.resolve() / ".snapshots" / filled.session_id
    step = getattr(module, name)

    def delete_the_files() -> None:
        shutil.rmtree(deployment.root / filled.session_id)
        shutil.rmtree(recorded)

    def step_of_the_copy(source: object, *rest: object) -> object:
        if source != recorded / "manifests":
            return step(source, *rest)
        if not after:
            delete_the_files()
        done = step(source, *rest)
        if after:
            delete_the_files()
        return done

    monkeypatch.setattr(module, name, step_of_the_copy)
    made = write_backup(deployment.config, tmp_path / "backup")
    monkeypatch.undo()
    files_left = files(deployment.root)
    deployment.wipe()

    restore_backup(deployment.config, tmp_path / "backup")

    assert made.deleted_meanwhile == (filled.session_id,)
    assert files(deployment.root) == files_left
    assert_only_the_fork_is_there(deployment, filled)


def test_a_backup_made_during_writes_holds_whole_logs(
    deployment: Deployment, tmp_path: Path
) -> None:
    filled = fill(deployment)

    async def write_meanwhile(store: EventStore) -> None:
        backup = asyncio.create_task(
            asyncio.to_thread(write_backup, deployment.config, tmp_path / "backup")
        )
        n = 0
        while not backup.done():
            n += 1
            await store.append(filled.session_id, [UserMessage(message_id=f"w{n}", text="x" * 99)])
        await backup

    deployment.use(write_meanwhile)
    deployment.wipe()
    restore_backup(deployment.config, tmp_path / "backup")

    async def check(store: EventStore) -> None:
        session = await store.get_session(filled.session_id)
        assert session is not None
        log = await store.read(filled.session_id)
        assert [event.seq for event in log] == list(range(1, session.head_seq + 1))

    deployment.use(check)


def test_a_backup_that_fails_is_removed(
    deployment: Deployment, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fill(deployment)

    def full(*arguments: object) -> None:
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

    monkeypatch.setattr(archive, "copy_sessions", full)

    with pytest.raises(BackupError, match="No space left"):
        write_backup(deployment.config, tmp_path / "backup")

    assert list((tmp_path / "backup").iterdir()) == []


def test_there_has_to_be_something_to_back_up_and_an_empty_place_for_it(
    deployment: Deployment, tmp_path: Path
) -> None:
    with pytest.raises(BackupError, match=r"no database at|holds no Singletree tables"):
        write_backup(deployment.config, tmp_path / "backup")
    fill(deployment)
    write_backup(deployment.config, tmp_path / "backup")

    with pytest.raises(BackupError, match="is not empty"):
        write_backup(deployment.config, tmp_path / "backup")

    nothing_kept = deployment.config.model_copy(update={"database_url": "memory://"})
    with pytest.raises(BackupError, match="memory store, which keeps nothing"):
        write_backup(nothing_kept, tmp_path / "another")


def test_a_backup_of_one_kind_of_database_is_not_restored_to_another(
    sqlite: Deployment, tmp_path: Path
) -> None:
    fill(sqlite)
    write_backup(sqlite.config, tmp_path / "backup")
    other = sqlite.config.model_copy(update={"database_url": "postgresql://u:pw@nowhere/db"})

    with pytest.raises(BackupError, match=r"of a sqlite database.*names a postgres one"):
        restore_backup(other, tmp_path / "backup")


def test_sqlite_what_was_deleted_is_not_in_a_backup(sqlite: Deployment, tmp_path: Path) -> None:
    async def write(store: EventStore) -> None:
        tenant = await store.create_tenant("acme")
        session = await store.create_session(tenant.id, SessionConfig())
        text = SECRET_TEXT * 100
        await store.append(session.id, [UserMessage(message_id="m1", text=text)])

    sqlite.use(write)
    live = Path(sqlite.config.database_url.removeprefix("sqlite:///"))
    with closing(sqlite3.connect(live, isolation_level=None)) as db:
        db.executescript(
            # Some builds of SQLite overwrite what is deleted; most, and this test, do not.
            "PRAGMA secure_delete = OFF; PRAGMA foreign_keys = ON; DELETE FROM sessions"
        )
    assert SECRET_TEXT.encode() in live.read_bytes()

    write_backup(sqlite.config, tmp_path / "backup")

    copy = tmp_path / "backup" / "database" / "singletree.db"
    assert SECRET_TEXT.encode() not in copy.read_bytes()


def overwrite_nothing_unasked(monkeypatch: pytest.MonkeyPatch) -> None:
    """Some builds of SQLite overwrite what is deleted from the start. Make this one like most."""
    connect = sqlite3.connect

    def as_most_builds(*arguments: Any, **options: Any) -> sqlite3.Connection:
        db = connect(*arguments, **options)
        db.execute("PRAGMA secure_delete = OFF").fetchall()
        return db

    monkeypatch.setattr(sqlite3, "connect", as_most_builds)


def write_two_logs(deployment: Deployment, seed: int) -> str:
    """Two sessions at work at the same time, so that their messages, of all sizes, share pages.
    Returns the id of the one that says SECRET_TEXT; the other one says "stays"."""
    sizes = random.Random(seed)

    async def write(store: EventStore) -> str:
        tenant = await store.create_tenant("acme")
        secret = await store.create_session(tenant.id, SessionConfig(), title=SECRET_TEXT)
        other = await store.create_session(tenant.id, SessionConfig(), title="stays")
        for n in range(60):
            for session, text in ((secret, SECRET_TEXT), (other, "stays")):
                message = UserMessage(message_id=f"m{n}", text=text * sizes.randrange(1, 80))
                await store.append(session.id, [message])
        return secret.id

    return deployment.use(write)


@pytest.mark.parametrize("seed", range(3))
@pytest.mark.parametrize("when", ["during the backup", "after the restore"])
def test_sqlite_a_deleted_session_is_not_left_in_the_restored_file(
    sqlite: Deployment, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, when: str, seed: int
) -> None:
    overwrite_nothing_unasked(monkeypatch)
    doomed = write_two_logs(sqlite, seed)
    copy_sessions = archive.copy_sessions

    def delete_then_copy(*arguments: Any) -> object:
        sqlite.use(lambda store: store.delete_session(doomed))
        return copy_sessions(*arguments)

    with monkeypatch.context() as patched:
        if when == "during the backup":
            patched.setattr(archive, "copy_sessions", delete_then_copy)
        write_backup(sqlite.config, tmp_path / "backup")
    sqlite.wipe()
    restore_backup(sqlite.config, tmp_path / "backup")
    if when == "after the restore":
        sqlite.use(lambda store: store.delete_session(doomed))

    restored = Path(sqlite.config.database_url.removeprefix("sqlite:///")).read_bytes()
    assert b"stays" in restored
    assert restored.count(SECRET_TEXT.encode()) == 0


def test_sqlite_a_log_left_by_a_deleted_database_is_not_applied_to_the_restored_one(
    sqlite: Deployment, tmp_path: Path
) -> None:
    """Deleting singletree.db and forgetting singletree.db-wal is an easy mistake."""
    fill(sqlite)
    write_backup(sqlite.config, tmp_path / "backup")
    before = rows(sqlite)
    path = Path(sqlite.config.database_url.removeprefix("sqlite:///"))
    wal = path.with_name(path.name + "-wal")

    async def keep_the_wal(store: EventStore) -> bytes:
        await store.create_tenant("only in the write-ahead log")
        return wal.read_bytes()

    left_behind = sqlite.use(keep_the_wal)
    assert left_behind
    sqlite.wipe()
    wal.write_bytes(left_behind)

    restore_backup(sqlite.config, tmp_path / "backup")

    assert rows(sqlite) == before
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]


@pytest.mark.postgres
def test_postgres_every_table_and_function_of_the_schema_is_known_from_the_migrations(
    postgres: Deployment,
) -> None:
    """What a migration makes in a way the backup does not recognise would be missing from it.
    A sequence is refused too: its position would have to be restored with the rows."""
    postgres.use(lambda store: store.get_tenant("ten_missing"))
    sql = "\n".join(migration.sql for migration in load_migrations("postgres"))

    known = {name for _, name in postgres_backup._TABLE.findall(sql)}

    assert known | {"schema_migrations"} == postgres.rows().keys()
    unlogged = known - set(postgres_backup._kept_tables(newest(postgres)))
    assert unlogged == {
        "bus_inflight",
        "admin_codes",
        "admin_sessions",
        "signin_states",
        "browser_sessions",
    }
    assert not re.search(r"\b(SERIAL|BIGSERIAL|IDENTITY|SEQUENCE)\b", sql, re.IGNORECASE)


def test_the_commands_say_what_they_did(
    sqlite: Deployment,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    main: Callable[..., int],
) -> None:
    filled = fill(sqlite)
    os.mkfifo(sqlite.root / filled.session_id / "pipe")
    backup = str(tmp_path / "backup")

    assert main("backup", backup) == 0
    said = capsys.readouterr().out.splitlines()
    assert said[:2] == [
        f"backed up to {backup}",
        f"database: sqlite, schema version {newest(sqlite)}",
    ]
    assert "sessions 2" in said[2]
    assert said[3].startswith("files: 6 (")
    assert said[4].startswith(f"left out from {filled.session_id}: 1 (")
    assert json.loads((tmp_path / "backup/backup.json").read_text())["left_out"] == {
        filled.session_id: 1
    }

    assert main("restore", backup) == 1
    assert "already holds data" in capsys.readouterr().err
    assert main("restore", backup, "--replace") == 0
    assert capsys.readouterr().out.startswith("restored the backup of 20")
