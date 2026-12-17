"""
vāk — Session history, insights & report store

Same async API as the old S3 store, backed by the shared SQLite/Turso database.
"""

import asyncio
import json
import logging
from datetime import datetime, timezone
from typing import Optional

from app.storage.db import Database, get_db

logger = logging.getLogger("vak.storage")


def _uid(user_id: str | None) -> str:
    return user_id or "default"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class HistoryStore:
    def __init__(self, db: Optional[Database] = None):
        self.db = db or get_db()
        self._init_db()

    def _init_db(self):
        with self.db.connection() as conn:
            cur = conn.cursor()
            cur.execute("""
            CREATE TABLE IF NOT EXISTS sessions (
                user_id TEXT NOT NULL,
                session_id TEXT NOT NULL,
                title TEXT NOT NULL,
                history_json TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (user_id, session_id)
            );
            """)
            cur.execute("""
            CREATE TABLE IF NOT EXISTS insights (
                user_id TEXT PRIMARY KEY,
                data_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """)
            cur.execute("""
            CREATE TABLE IF NOT EXISTS reports (
                user_id TEXT NOT NULL,
                session_id TEXT NOT NULL,
                data_json TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (user_id, session_id)
            );
            """)

    async def _run(self, fn, *args):
        return await asyncio.to_thread(fn, *args)

    # ── Session transcripts ──

    def _load_history(self, session_id: str, user_id: str | None) -> list[dict]:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT history_json FROM sessions WHERE user_id = ? AND session_id = ?;",
                (_uid(user_id), session_id),
            ).fetchone()
        return json.loads(row["history_json"]) if row else []

    def _save_history(self, session_id: str, history: list[dict], title: str, user_id: str | None):
        uid = _uid(user_id)
        with self.db.connection() as conn:
            if not title:
                row = conn.execute(
                    "SELECT title FROM sessions WHERE user_id = ? AND session_id = ?;", (uid, session_id)
                ).fetchone()
                title = row["title"] if row else f"Shift {session_id[:6].upper()}"
            conn.execute(
                """INSERT INTO sessions (user_id, session_id, title, history_json, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(user_id, session_id) DO UPDATE SET
                    title = excluded.title, history_json = excluded.history_json, updated_at = excluded.updated_at;""",
                (uid, session_id, title, json.dumps(history, ensure_ascii=False), _now()),
            )

    def _list_sessions(self, user_id: str | None) -> list[dict]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT session_id, title, updated_at FROM sessions WHERE user_id = ? ORDER BY updated_at DESC;",
                (_uid(user_id),),
            ).fetchall()
        return [
            {"session_id": r["session_id"], "title": r["title"], "last_modified": r["updated_at"]}
            for r in rows
        ]

    async def load_history(self, session_id: str, user_id: str | None = None) -> list[dict]:
        try:
            return await self._run(self._load_history, session_id, user_id)
        except Exception as e:
            logger.error(f"Failed to load history for session {session_id}: {e}", exc_info=True)
            return []

    async def save_history(self, session_id: str, history: list[dict], title: str = "", user_id: str | None = None):
        try:
            await self._run(self._save_history, session_id, history, title, user_id)
        except Exception as e:
            logger.error(f"Failed to save history for session {session_id}: {e}", exc_info=True)

    async def list_sessions(self, user_id: str | None = None) -> list[dict]:
        try:
            return await self._run(self._list_sessions, user_id)
        except Exception as e:
            logger.error(f"Failed to list sessions: {e}", exc_info=True)
            return []

    # ── User insights ──

    def _load_insights(self, user_id: str) -> dict:
        with self.db.connection() as conn:
            row = conn.execute("SELECT data_json FROM insights WHERE user_id = ?;", (_uid(user_id),)).fetchone()
        return json.loads(row["data_json"]) if row else {}

    def _save_insights(self, user_id: str, insights: dict):
        with self.db.connection() as conn:
            conn.execute(
                """INSERT INTO insights (user_id, data_json, updated_at) VALUES (?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET data_json = excluded.data_json, updated_at = excluded.updated_at;""",
                (_uid(user_id), json.dumps(insights, ensure_ascii=False), _now()),
            )

    async def load_insights(self, user_id: str = "default") -> dict:
        try:
            return await self._run(self._load_insights, user_id)
        except Exception as e:
            logger.error(f"Failed to load insights for {user_id}: {e}", exc_info=True)
            return {}

    async def save_insights(self, user_id: str, insights: dict):
        try:
            await self._run(self._save_insights, user_id, insights)
        except Exception as e:
            logger.error(f"Failed to save insights for {user_id}: {e}", exc_info=True)

    # ── Session reports ──

    def _load_report(self, session_id: str, user_id: str | None) -> dict | None:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT data_json FROM reports WHERE user_id = ? AND session_id = ?;", (_uid(user_id), session_id)
            ).fetchone()
        return json.loads(row["data_json"]) if row else None

    def _save_report(self, session_id: str, report: dict, user_id: str | None):
        with self.db.connection() as conn:
            conn.execute(
                """INSERT INTO reports (user_id, session_id, data_json, updated_at) VALUES (?, ?, ?, ?)
                ON CONFLICT(user_id, session_id) DO UPDATE SET data_json = excluded.data_json, updated_at = excluded.updated_at;""",
                (_uid(user_id), session_id, json.dumps(report, ensure_ascii=False), _now()),
            )

    async def load_report(self, session_id: str, user_id: str | None = None) -> dict | None:
        try:
            return await self._run(self._load_report, session_id, user_id)
        except Exception as e:
            logger.error(f"Failed to load report for session {session_id}: {e}", exc_info=True)
            return None

    async def save_report(self, session_id: str, report: dict, user_id: str | None = None):
        try:
            await self._run(self._save_report, session_id, report, user_id)
        except Exception as e:
            logger.error(f"Failed to save report for session {session_id}: {e}", exc_info=True)

    # ── Data sovereignty (DPDP Act 2023) ──

    def _export_user_data(self, user_id: str) -> dict:
        uid = _uid(user_id)
        with self.db.connection() as conn:
            sessions = conn.execute(
                "SELECT session_id, title, history_json, updated_at FROM sessions WHERE user_id = ? ORDER BY updated_at DESC;",
                (uid,),
            ).fetchall()
            reports = conn.execute("SELECT session_id, data_json FROM reports WHERE user_id = ?;", (uid,)).fetchall()
        return {
            "user_id": uid,
            "exported_at": _now(),
            "sessions": [
                {
                    "session_id": s["session_id"],
                    "title": s["title"],
                    "last_modified": s["updated_at"],
                    "history": json.loads(s["history_json"]),
                }
                for s in sessions
            ],
            "insights": self._load_insights(uid),
            "reports": [{"session_id": r["session_id"], "report": json.loads(r["data_json"])} for r in reports],
        }

    def _delete_user_data(self, user_id: str) -> bool:
        if not user_id or user_id in ("default", "anonymous"):
            return False
        with self.db.connection() as conn:
            for table in ("sessions", "insights", "reports"):
                conn.execute(f"DELETE FROM {table} WHERE user_id = ?;", (user_id,))
        return True

    async def export_user_data(self, user_id: str) -> dict:
        return await self._run(self._export_user_data, user_id)

    async def delete_user_data(self, user_id: str) -> bool:
        return await self._run(self._delete_user_data, user_id)
