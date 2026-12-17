"""
Unit tests for CommitmentStore & Event Log (§4)
"""

import sys
import unittest
import tempfile
import os
from pathlib import Path

# Add backend to path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

from app.models.commitment import Commitment, Goal, UserModel
from app.storage.commitment_store import CommitmentStore


class TestCommitmentStore(unittest.TestCase):

    def setUp(self):
        # Create a temporary database for test isolation
        self.temp_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.temp_db.close()
        self.store = CommitmentStore(db_path=self.temp_db.name)

    def tearDown(self):
        if os.path.exists(self.temp_db.name):
            os.unlink(self.temp_db.name)

    def test_create_and_retrieve_commitment(self):
        c = Commitment(
            user_id="user_test",
            text_en="Finish report",
            quote_original="Kal report submit karunga",
            due_at="2026-10-01T17:00:00+05:30",
            category="work"
        )
        created = self.store.create_commitment(c)
        self.assertEqual(created.id, c.id)

        retrieved = self.store.get_commitment(c.id)
        self.assertIsNotNone(retrieved)
        self.assertEqual(retrieved.text_en, "Finish report")
        self.assertEqual(retrieved.state, "PROPOSED")

        # Check that 'created' event was logged automatically
        events = self.store.get_events(c.id)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].type, "created")

    def test_state_transition_and_event_logging(self):
        c = Commitment(
            user_id="user_test",
            text_en="Morning run",
            quote_original="Morning run",
            state="PROPOSED"
        )
        self.store.create_commitment(c)

        # Transition PROPOSED -> CONFIRMED
        updated, ev = self.store.update_commitment_state(c.id, "CONFIRMED")
        self.assertEqual(updated.state, "CONFIRMED")
        self.assertEqual(ev.type, "confirmed")

        # Verify event history
        events = self.store.get_events(c.id)
        self.assertEqual(len(events), 2)
        self.assertEqual(events[0].type, "created")
        self.assertEqual(events[1].type, "confirmed")

    def test_list_commitments_filter(self):
        c1 = Commitment(user_id="u1", text_en="Task 1", quote_original="Task 1", state="CONFIRMED")
        c2 = Commitment(user_id="u1", text_en="Task 2", quote_original="Task 2", state="SCHEDULED")
        c3 = Commitment(user_id="u2", text_en="Task 3", quote_original="Task 3", state="CONFIRMED")

        self.store.create_commitment(c1)
        self.store.create_commitment(c2)
        self.store.create_commitment(c3)

        u1_all = self.store.list_commitments("u1")
        self.assertEqual(len(u1_all), 2)

        u1_sched = self.store.list_commitments("u1", states=["SCHEDULED"])
        self.assertEqual(len(u1_sched), 1)
        self.assertEqual(u1_sched[0].text_en, "Task 2")

    def test_goal_storage(self):
        g = Goal(
            user_id="u1",
            title="Master Competitive Programming",
            status="active",
            evidence=[{"session_id": "sess_1", "quote": "I want to get good at CP"}]
        )
        self.store.save_goal(g)

        goals = self.store.list_goals("u1")
        self.assertEqual(len(goals), 1)
        self.assertEqual(goals[0].title, "Master Competitive Programming")
        self.assertEqual(goals[0].status, "active")

    def test_user_model_storage(self):
        m = self.store.get_user_model("u1")
        self.assertEqual(m.user_id, "u1")
        self.assertEqual(m.capacity_min_p50, 75)

        m.capacity_min_p50 = 90
        m.consecutive_misses["study"] = 1
        self.store.save_user_model(m)

        updated_m = self.store.get_user_model("u1")
        self.assertEqual(updated_m.capacity_min_p50, 90)
        self.assertEqual(updated_m.consecutive_misses["study"], 1)


if __name__ == "__main__":
    unittest.main()
