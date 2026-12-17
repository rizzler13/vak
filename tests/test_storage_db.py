"""
Storage tests for the shared DB layer and HistoryStore, on both backends:
plain sqlite3 and libsql (Turso path, with remote sync stubbed out).
"""

import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

import app.storage.db as dbm
from app.config import settings
from app.models.commitment import Commitment
from app.storage.commitment_store import CommitmentStore
from app.storage.history_store import HistoryStore


class _NoSyncConn:
    """libsql connection with sync() stubbed, so the Turso path runs offline."""

    def __init__(self, conn):
        self._conn = conn

    def sync(self):
        pass

    def __getattr__(self, name):
        return getattr(self._conn, name)


def _make_libsql_db(tmp: str) -> dbm.Database:
    import libsql

    real_connect = libsql.connect
    with mock.patch.object(dbm, "DATA_DIR", Path(tmp)), \
         mock.patch.object(settings, "turso_database_url", "libsql://test"), \
         mock.patch.object(libsql, "connect", lambda path, **kw: _NoSyncConn(real_connect(path))):
        return dbm.Database()


class _StorageCases:
    def make_db(self, tmp: str) -> dbm.Database:
        raise NotImplementedError

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.db = self.make_db(self.tmp)
        self.history = HistoryStore(self.db)

    def test_history_roundtrip_and_title_kept(self):
        async def run():
            await self.history.save_history("s1", [{"role": "user", "content": "naale gym ge hogtini"}], title="Gym", user_id="u1")
            await self.history.save_history("s1", [{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}], user_id="u1")
            self.assertEqual(len(await self.history.load_history("s1", "u1")), 2)
            sessions = await self.history.list_sessions("u1")
            self.assertEqual([(s["session_id"], s["title"]) for s in sessions], [("s1", "Gym")])
            self.assertEqual(await self.history.load_history("s1", "someone_else"), [])

        asyncio.run(run())

    def test_export_and_delete(self):
        async def run():
            await self.history.save_history("s1", [{"role": "user", "content": "hi"}], user_id="u1")
            await self.history.save_insights("u1", {"peak": "morning"})
            await self.history.save_report("s1", {"score": 1}, user_id="u1")
            export = await self.history.export_user_data("u1")
            self.assertEqual(export["insights"], {"peak": "morning"})
            self.assertEqual(export["reports"], [{"session_id": "s1", "report": {"score": 1}}])
            self.assertTrue(await self.history.delete_user_data("u1"))
            self.assertEqual(await self.history.list_sessions("u1"), [])
            self.assertEqual(await self.history.load_insights("u1"), {})

        asyncio.run(run())

    def test_commitment_store_on_shared_db(self):
        with mock.patch.object(dbm, "_default_db", self.db):
            store = CommitmentStore()
        c = Commitment(user_id="u1", text_en="Finish report", quote_original="Kal report submit karunga")
        store.create_commitment(c)
        self.assertEqual(store.get_commitment(c.id).text_en, "Finish report")
        self.assertEqual(len(store.get_events(c.id)), 1)

    def test_failed_transaction_rolls_back(self):
        with self.assertRaises(RuntimeError):
            with self.db.connection() as conn:
                conn.execute("INSERT INTO insights (user_id, data_json, updated_at) VALUES ('u2', '{}', 'now');")
                raise RuntimeError("boom")
        self.assertEqual(asyncio.run(self.history.load_insights("u2")), {})


class TestSqliteStorage(_StorageCases, unittest.TestCase):
    def make_db(self, tmp):
        return dbm.Database(str(Path(tmp) / "test.db"))


class TestLibsqlStorage(_StorageCases, unittest.TestCase):
    def make_db(self, tmp):
        db = _make_libsql_db(tmp)
        self.assertTrue(db.turso)
        return db


if __name__ == "__main__":
    unittest.main()
