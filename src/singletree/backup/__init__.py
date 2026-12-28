"""Backup and restore of everything a server keeps: its database and the files of its sessions.
Only who is signed in to the admin page is left out.

A backup is a directory:

    backup.json   what it is (`Manifest`); written last, so a backup without it is unfinished
    database/     SQLite: one file, singletree.db. PostgreSQL: one file per table, <table>.copy
    files/        laid out like `sandbox.root`: <session id>/ and .snapshots/<session id>/

The database is copied first, in one consistent snapshot, and the files after it. A recorded
workspace is on disk before the log names it and stays there as long as its session, so every
one that the copied log names is still there when the files are copied. The other way round, the
log could name one that was recorded after the files had been copied.
"""

from __future__ import annotations

from singletree.backup.archive import describe, restore_backup, write_backup
from singletree.backup.format import BackupError, Manifest

__all__ = ["BackupError", "Manifest", "describe", "restore_backup", "write_backup"]
