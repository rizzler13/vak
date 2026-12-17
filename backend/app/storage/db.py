"""
vāk — Shared database connection

Local SQLite file by default. When TURSO_DATABASE_URL is set, uses a libsql
embedded replica: reads hit a local file, writes go to the Turso primary,
so data survives container restarts on ephemeral hosts.
"""

import logging
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Optional

from app.config import settings

logger = logging.getLogger("vak.db")

DATA_DIR = Path(__file__).resolve().parent.parent.parent / "data"


class _DictCursor:
    """Wraps a libsql cursor so rows support row["col"] and dict(row) like sqlite3.Row."""

    def __init__(self, cursor):
        self._cursor = cursor

    def execute(self, sql, params=()):
        self._cursor.execute(sql, params)
        return self

    def executemany(self, sql, seq):
        self._cursor.executemany(sql, seq)
        return self

    def _to_dict(self, row):
        if row is None:
            return None
        cols = [d[0] for d in self._cursor.description]
        return dict(zip(cols, row))

    def fetchone(self):
        return self._to_dict(self._cursor.fetchone())

    def fetchall(self):
        return [self._to_dict(r) for r in self._cursor.fetchall()]

    def __getattr__(self, name):
        return getattr(self._cursor, name)


class _DictConnection:
    def __init__(self, conn):
        self._conn = conn

    def cursor(self):
        return _DictCursor(self._conn.cursor())

    def execute(self, sql, params=()):
        return self.cursor().execute(sql, params)

    def __getattr__(self, name):
        return getattr(self._conn, name)


class Database:
    def __init__(self, db_path: Optional[str] = None):
        self.turso = bool(settings.turso_database_url) and db_path is None
        self._lock = threading.RLock()
        self._conn = None

        if self.turso:
            import libsql

            DATA_DIR.mkdir(parents=True, exist_ok=True)
            self.db_path = str(DATA_DIR / "turso_replica.db")
            self._conn = libsql.connect(
                self.db_path,
                sync_url=settings.turso_database_url,
                auth_token=settings.turso_auth_token,
            )
            self._conn.sync()
            logger.info("Connected to Turso (embedded replica).")
        elif db_path is None:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            self.db_path = str(DATA_DIR / "commitments.db")
        else:
            self.db_path = db_path

    @contextmanager
    def connection(self):
        """Yields a connection inside a transaction; commits on success, rolls back on error."""
        if self.turso:
            with self._lock:
                conn = _DictConnection(self._conn)
                try:
                    yield conn
                    self._conn.commit()
                except Exception:
                    self._conn.rollback()
                    raise
            return

        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()


_default_db: Optional[Database] = None


def get_db() -> Database:
    global _default_db
    if _default_db is None:
        _default_db = Database()
    return _default_db
