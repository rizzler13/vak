"""
OAuth state signing and encrypted token storage.
"""

import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

from app.config import settings
from app.integrations import google_oauth
from app.storage.db import Database


class TestGoogleOAuth(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(settings, "app_secret", "test-secret")
        p.start()
        self.addCleanup(p.stop)

    def test_state_roundtrip_and_tamper(self):
        state = google_oauth.make_state("user_1")
        self.assertEqual(google_oauth.read_state(state), "user_1")
        payload, sig = state.rsplit(".", 1)
        self.assertIsNone(google_oauth.read_state(payload + "." + "0" * len(sig)))
        self.assertIsNone(google_oauth.read_state("nonsense"))

    def test_state_expires(self):
        state = google_oauth.make_state("user_1")
        with mock.patch.object(google_oauth.time, "time", return_value=time.time() + 3600):
            self.assertIsNone(google_oauth.read_state(state))

    def test_tokens_encrypted_at_rest(self):
        db = Database(str(Path(tempfile.mkdtemp()) / "t.db"))
        store = google_oauth.GoogleTokenStore(db)
        store.save("u1", {"refresh_token": "SECRET_REFRESH", "access_token": "a"}, email="me@example.com")
        store.set_extra("u1", vak_calendar_id="cal_1")

        record = store.load("u1")
        self.assertEqual(record["token"]["refresh_token"], "SECRET_REFRESH")
        self.assertEqual(record["email"], "me@example.com")
        self.assertEqual(record["extra"], {"vak_calendar_id": "cal_1"})

        with db.connection() as conn:
            raw = conn.execute("SELECT token_enc FROM oauth_tokens").fetchone()["token_enc"]
        self.assertNotIn("SECRET_REFRESH", raw)

        with mock.patch.object(settings, "app_secret", "different"):
            self.assertIsNone(store.load("u1"))

        store.delete("u1")
        self.assertIsNone(store.load("u1"))

    def test_auth_url_has_no_send_scope(self):
        with mock.patch.object(settings, "google_client_id", "cid"):
            url = google_oauth.auth_url("u1")
        self.assertIn("gmail.compose", url)
        self.assertNotIn("gmail.send", url)
        self.assertIn("calendar.app.created", url)


if __name__ == "__main__":
    unittest.main()
