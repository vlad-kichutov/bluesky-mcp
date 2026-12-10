"""State that outlives the process: write budget spends and the audit trail.

One SQLite file (stdlib ``sqlite3``) in the user's data directory. It holds times,
tool names, targets and results: never post text, never secrets. Previews stay in
memory on purpose: a restart should drop an approval that was never acted on.

Two server processes for the same account (two clients, say) share the file, so
they share one write budget: a reservation counts and writes inside one
``BEGIN IMMEDIATE`` transaction, which SQLite serializes across processes.
"""

from __future__ import annotations

import os
import sqlite3
import stat
import sys
import threading
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

from bluesky_mcp.config import ConfigError

APP_DIR = "bluesky-mcp"
DB_NAME = "state.db"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS spends (
    account TEXT NOT NULL,
    at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS spends_by_account ON spends (account, at);
CREATE TABLE IF NOT EXISTS audit (
    time TEXT NOT NULL,
    account TEXT NOT NULL,
    tool TEXT NOT NULL,
    target TEXT NOT NULL,
    result TEXT NOT NULL,
    preview_id TEXT,
    record_uri TEXT,
    detail TEXT
);
"""


def default_data_dir(environ: Mapping[str, str] = os.environ, platform: str = sys.platform) -> Path:
    """Where per-user state lives on this platform, without extra dependencies."""
    home = Path(environ.get("HOME") or Path.home())
    if platform == "darwin":
        return home / "Library" / "Application Support" / APP_DIR
    if platform == "win32":
        base = environ.get("LOCALAPPDATA")
        return (Path(base) if base else home / "AppData" / "Local") / APP_DIR
    state = environ.get("XDG_STATE_HOME")  # XDG: state that should persist, not config
    return (Path(state) if state else home / ".local" / "state") / APP_DIR


def _private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or (hasattr(os, "getuid") and info.st_uid != os.getuid()):
        raise OSError(f"{path} is not a folder owned by this user")


def _private_file(path: Path) -> None:
    """Create ``path`` 0600 if missing; refuse a symlink or someone else's file."""
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or (hasattr(os, "getuid") and info.st_uid != os.getuid()):
            raise OSError(f"{path} is not a regular file owned by this user")
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)  # O_CREAT's mode only applies to new files
    finally:
        os.close(fd)


class StateDB:
    """The state file. Sync calls: each is a few rows on a local disk.

    The SDK runs sync resource handlers in worker threads, so the connection may
    be used from several threads; one lock serializes every use of it.
    """

    def __init__(self, folder: Path) -> None:
        self.path = folder / DB_NAME
        try:
            _private_dir(folder)
            _private_file(self.path)
            self._db = sqlite3.connect(
                self.path, isolation_level=None, timeout=5.0, check_same_thread=False
            )
            self._db.executescript(_SCHEMA)
        except (OSError, sqlite3.Error) as exc:
            raise ConfigError(f"BLUESKY_DATA_DIR: cannot use {folder}: {exc}") from None
        self._lock = threading.RLock()

    @contextmanager
    def transaction(self) -> Generator[sqlite3.Connection]:
        """A write transaction that other processes (and threads) wait for."""
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield self._db
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")

    def _run(self, sql: str, args: tuple[object, ...] = ()) -> list[tuple[object, ...]]:
        with self._lock:
            return self._db.execute(sql, args).fetchall()

    # -- budget --

    def spends(self, account: str, since: datetime) -> list[datetime]:
        rows = self._run(
            "SELECT at FROM spends WHERE account = ? AND at > ? ORDER BY at",
            (account, since.timestamp()),
        )
        return [datetime.fromtimestamp(cast(float, at), UTC) for (at,) in rows]

    def add_spends(self, account: str, times: list[datetime]) -> None:
        with self._lock:
            self._db.executemany(
                "INSERT INTO spends (account, at) VALUES (?, ?)",
                [(account, t.timestamp()) for t in times],
            )

    def remove_latest_spends(self, account: str, n: int) -> None:
        self._run(
            "DELETE FROM spends WHERE rowid IN "
            "(SELECT rowid FROM spends WHERE account = ? ORDER BY at DESC, rowid DESC LIMIT ?)",
            (account, n),
        )

    def forget_spends(self, account: str, before: datetime) -> None:
        self._run("DELETE FROM spends WHERE account = ? AND at <= ?", (account, before.timestamp()))

    # -- audit --

    def add_audit(self, account: str, entry: Mapping[str, str]) -> None:
        self._run(
            "INSERT INTO audit (time, account, tool, target, result, preview_id, record_uri, "
            "detail) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                entry["time"],
                account,
                entry["tool"],
                entry["target"],
                entry["result"],
                entry.get("preview_id"),
                entry.get("record_uri"),
                entry.get("detail"),
            ),
        )

    def audit_entries(self, account: str) -> list[dict[str, str]]:
        cursor = self._db.execute(
            "SELECT time, tool, target, result, preview_id, record_uri, detail FROM audit "
            "WHERE account = ? ORDER BY rowid",
            (account,),
        )
        names = [d[0] for d in cursor.description]
        return [{k: v for k, v in zip(names, row, strict=True) if v is not None} for row in cursor]

    def close(self) -> None:
        with self._lock:
            self._db.close()
