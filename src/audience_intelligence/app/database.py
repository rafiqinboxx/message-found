from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
from typing import Iterator


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class _ClosingConnection(sqlite3.Connection):
    """A connection that closes itself when its `with` block ends.

    `sqlite3`'s own context manager only commits or rolls back, so `with database.connect() as c:` left the
    connection — and its file descriptor — open until the garbage collector reached it. On a host with the usual
    1024-descriptor limit that exhausts part-way through a run (found on the Ubuntu 26.04 server, 2026-09-16, where
    the tests failed with `OSError: [Errno 24] Too many open files`; this Mac's much larger limit hid it).
    """

    def __exit__(self, *exception):
        try:
            return super().__exit__(*exception)
        finally:
            self.close()


class Database:
    """Small SQLite boundary; each operation receives its own thread-safe connection."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, timeout=30, isolation_level=None, factory=_ClosingConnection)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA busy_timeout = 30000")
        return connection

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        connection = self.connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            yield connection
            connection.execute("COMMIT")
        except Exception:
            connection.execute("ROLLBACK")
            raise
        finally:
            connection.close()

    def migrate(self) -> list[str]:
        migration_dir = Path(__file__).with_name("migrations")
        applied: list[str] = []
        connection = self.connect()
        try:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations "
                "(version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)"
            )
            existing = {
                str(row["version"])
                for row in connection.execute("SELECT version FROM schema_migrations")
            }
            for path in sorted(migration_dir.glob("*.sql")):
                if path.stem in existing:
                    continue
                connection.executescript(path.read_text(encoding="utf-8"))
                connection.execute(
                    "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                    (path.stem, utc_now()),
                )
                applied.append(path.stem)
        finally:
            connection.close()
        return applied
