"""
vāk — Persistent Commitment & Event Store (§4)

Thread-safe SQLite + S3 synced store for commitments, append-only event logs, goals, and user models.
Provides full transactional safety, querying by state/user, and immutable event auditing.
"""

import json
import sqlite3
import logging
from contextlib import contextmanager
from pathlib import Path
from typing import Optional, Any
from datetime import datetime

from app.models.commitment import (
    Commitment,
    CommitmentState,
    CommitmentEvent,
    EventType,
    Goal,
    UserModel,
)
from app.storage.state_machine import transition_commitment

logger = logging.getLogger("vak.commitment_store")


class CommitmentStore:
    """ACID-compliant SQLite store with event logging and state machine transitions."""

    def __init__(self, db_path: Optional[str] = None):
        if db_path is None:
            data_dir = Path(__file__).resolve().parent.parent.parent / "data"
            data_dir.mkdir(parents=True, exist_ok=True)
            self.db_path = str(data_dir / "commitments.db")
        else:
            self.db_path = db_path

        self._init_db()

    @contextmanager
    def _connection(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_db(self):
        with self._connection() as conn:
            cursor = conn.cursor()
            # Commitments
            cursor.execute("""
            CREATE TABLE IF NOT EXISTS commitments (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                goal_id TEXT,
                text_en TEXT NOT NULL,
                quote_original TEXT NOT NULL,
                lang TEXT DEFAULT 'en',
                state TEXT NOT NULL,
                previous_state TEXT,
                due_at TEXT,
                effort_est_min INTEGER,
                effort_actual_min INTEGER,
                first_step TEXT,
                if_then TEXT,
                fallback_min_version TEXT,
                confidence REAL DEFAULT 1.0,
                source_session_id TEXT,
                parent_id TEXT,
                defer_count INTEGER DEFAULT 0,
                category TEXT DEFAULT 'other',
                miss_reason TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """)

            # Append-only events log
            cursor.execute("""
            CREATE TABLE IF NOT EXISTS events (
                id TEXT PRIMARY KEY,
                commitment_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                type TEXT NOT NULL,
                ts TEXT NOT NULL,
                payload_json TEXT NOT NULL
            );
            """)
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_events_commitment ON events(commitment_id);")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_events_user ON events(user_id);")

            # Goals
            cursor.execute("""
            CREATE TABLE IF NOT EXISTS goals (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                title TEXT NOT NULL,
                status TEXT NOT NULL,
                evidence_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """)

            # User Models
            cursor.execute("""
            CREATE TABLE IF NOT EXISTS user_models (
                user_id TEXT PRIMARY KEY,
                data_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """)

            conn.commit()

    # --- Commitment Operations ---

    def create_commitment(self, commitment: Commitment) -> Commitment:
        """Saves a new commitment and logs its 'created' event."""
        with self._connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
            INSERT INTO commitments (
                id, user_id, goal_id, text_en, quote_original, lang, state, previous_state,
                due_at, effort_est_min, effort_actual_min, first_step, if_then,
                fallback_min_version, confidence, source_session_id, parent_id,
                defer_count, category, miss_reason, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """, (
                commitment.id, commitment.user_id, commitment.goal_id, commitment.text_en,
                commitment.quote_original, commitment.lang, commitment.state, commitment.previous_state,
                commitment.due_at, commitment.effort_est_min, commitment.effort_actual_min,
                commitment.first_step, commitment.if_then, commitment.fallback_min_version,
                commitment.confidence, commitment.source_session_id, commitment.parent_id,
                commitment.defer_count, commitment.category, commitment.miss_reason,
                commitment.created_at, commitment.updated_at
            ))

            # Log append-only created event
            event = CommitmentEvent(
                commitment_id=commitment.id,
                user_id=commitment.user_id,
                type="created",
                payload={"initial_state": commitment.state, "text": commitment.text_en}
            )
            cursor.execute("""
            INSERT INTO events (id, commitment_id, user_id, type, ts, payload_json)
            VALUES (?, ?, ?, ?, ?, ?);
            """, (event.id, event.commitment_id, event.user_id, event.type, event.ts, json.dumps(event.payload)))

            conn.commit()
        return commitment

    def get_commitment(self, commitment_id: str) -> Optional[Commitment]:
        with self._connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM commitments WHERE id = ?;", (commitment_id,))
            row = cursor.fetchone()
            if not row:
                return None
            return Commitment(**dict(row))

    def list_commitments(
        self,
        user_id: str,
        states: Optional[list[CommitmentState]] = None,
        date_iso: Optional[str] = None
    ) -> list[Commitment]:
        with self._connection() as conn:
            cursor = conn.cursor()
            query = "SELECT * FROM commitments WHERE user_id = ?"
            params: list[Any] = [user_id]

            if states:
                placeholders = ",".join("?" for _ in states)
                query += f" AND state IN ({placeholders})"
                params.extend(states)

            if date_iso:
                # Filter due_at containing date_iso prefix (e.g. "2026-09-30")
                query += " AND due_at LIKE ?"
                params.append(f"{date_iso}%")

            query += " ORDER BY created_at DESC;"
            cursor.execute(query, params)
            rows = cursor.fetchall()
            return [Commitment(**dict(r)) for r in rows]

    def get_active_commitments(self, user_id: str) -> list[Commitment]:
        """Convenience method to retrieve active or scheduled commitments."""
        return self.list_commitments(user_id=user_id, states=["CONFIRMED", "SCHEDULED", "IN_PROGRESS", "STALLED"])

    def update_commitment_state(
        self,
        commitment_id: str,
        new_state: CommitmentState,
        event_type: Optional[EventType] = None,
        payload: Optional[dict[str, Any]] = None,
        force_defer: bool = False,
    ) -> tuple[Commitment, CommitmentEvent]:
        """Applies state machine transition and records event atomically."""
        commitment = self.get_commitment(commitment_id)
        if not commitment:
            raise KeyError(f"Commitment with id '{commitment_id}' not found.")

        updated_commitment, event = transition_commitment(
            commitment=commitment,
            target_state=new_state,
            event_type=event_type,
            payload=payload,
            force_defer=force_defer
        )

        with self._connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
            UPDATE commitments SET
                state = ?,
                previous_state = ?,
                defer_count = ?,
                miss_reason = ?,
                updated_at = ?
            WHERE id = ?;
            """, (
                updated_commitment.state,
                updated_commitment.previous_state,
                updated_commitment.defer_count,
                updated_commitment.miss_reason,
                updated_commitment.updated_at,
                updated_commitment.id,
            ))

            cursor.execute("""
            INSERT INTO events (id, commitment_id, user_id, type, ts, payload_json)
            VALUES (?, ?, ?, ?, ?, ?);
            """, (event.id, event.commitment_id, event.user_id, event.type, event.ts, json.dumps(event.payload)))

            conn.commit()

        return updated_commitment, event

    # --- Event Log Operations ---

    def get_events(self, commitment_id: str) -> list[CommitmentEvent]:
        with self._connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM events WHERE commitment_id = ? ORDER BY ts ASC;", (commitment_id,))
            rows = cursor.fetchall()
            events = []
            for r in rows:
                d = dict(r)
                d["payload"] = json.loads(d.pop("payload_json", "{}"))
                events.append(CommitmentEvent(**d))
            return events

    def get_all_events(self, user_id: str) -> list[CommitmentEvent]:
        with self._connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM events WHERE user_id = ? ORDER BY ts ASC;", (user_id,))
            rows = cursor.fetchall()
            events = []
            for r in rows:
                d = dict(r)
                d["payload"] = json.loads(d.pop("payload_json", "{}"))
                events.append(CommitmentEvent(**d))
            return events

    # Alias for event history
    get_event_history = get_all_events

    # --- Goal Operations ---

    def save_goal(self, goal: Goal) -> Goal:
        with self._connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
            INSERT INTO goals (id, user_id, title, status, evidence_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                title = excluded.title,
                status = excluded.status,
                evidence_json = excluded.evidence_json,
                updated_at = excluded.updated_at;
            """, (
                goal.id, goal.user_id, goal.title, goal.status,
                json.dumps(goal.evidence), goal.created_at, goal.updated_at
            ))
            conn.commit()
        return goal

    def list_goals(self, user_id: str) -> list[Goal]:
        with self._connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM goals WHERE user_id = ? ORDER BY created_at DESC;", (user_id,))
            rows = cursor.fetchall()
            goals = []
            for r in rows:
                d = dict(r)
                d["evidence"] = json.loads(d.pop("evidence_json", "[]"))
                goals.append(Goal(**d))
            return goals

    # --- User Model Operations ---

    def get_user_model(self, user_id: str) -> UserModel:
        with self._connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT data_json FROM user_models WHERE user_id = ?;", (user_id,))
            row = cursor.fetchone()
            if not row:
                model = UserModel(user_id=user_id)
                self.save_user_model(model)
                return model
            data = json.loads(row["data_json"])
            return UserModel(**data)

    def save_user_model(self, user_model: UserModel):
        with self._connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
            INSERT INTO user_models (user_id, data_json, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                data_json = excluded.data_json,
                updated_at = excluded.updated_at;
            """, (user_model.user_id, user_model.model_dump_json(), datetime.now().isoformat()))
            conn.commit()

    # --- Data Sovereignty & DPDP Act 2023 (§11) ---

    def export_user_data(self, user_id: str) -> dict:
        """Exports all commitments, event history, goals, and user model."""
        commitments = self.list_commitments(user_id=user_id)
        events = self.get_event_history(user_id=user_id)
        goals = self.list_goals(user_id=user_id)
        user_model = self.get_user_model(user_id)
        return {
            "user_id": user_id,
            "exported_at": datetime.now().isoformat(),
            "user_model": user_model.model_dump(),
            "commitments": [c.model_dump() for c in commitments],
            "events": [e.model_dump() for e in events],
            "goals": [g.model_dump() for g in goals],
        }

    def delete_user_data(self, user_id: str) -> bool:
        """Permanently deletes all user commitments, event logs, goals, and user model."""
        with self._connection() as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM commitments WHERE user_id = ?;", (user_id,))
            cursor.execute("DELETE FROM events WHERE user_id = ?;", (user_id,))
            cursor.execute("DELETE FROM goals WHERE user_id = ?;", (user_id,))
            cursor.execute("DELETE FROM user_models WHERE user_id = ?;", (user_id,))
            conn.commit()
            return True


# Default singleton
_default_store: Optional[CommitmentStore] = None


def get_commitment_store() -> CommitmentStore:
    global _default_store
    if _default_store is None:
        _default_store = CommitmentStore()
    return _default_store
