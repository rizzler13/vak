"""
Unit tests for Close-Out Session & Miss Diagnosis Engine (§6.6, §6.7)
"""

import sys
import unittest
import asyncio
import tempfile
import os
from pathlib import Path

# Add backend to path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

from app.models.commitment import Commitment, UserModel
from app.storage.commitment_store import CommitmentStore
from app.llm.closeout import (
    diagnose_miss,
    run_closeout_session,
    CloseOutItemReview,
    INTERVENTIONS,
)


class TestCloseOutSession(unittest.TestCase):

    def setUp(self):
        self.temp_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.temp_db.close()
        self.store = CommitmentStore(db_path=self.temp_db.name)

        # Setup commitments for user
        self.c1 = Commitment(
            user_id="user_closeout",
            text_en="Write CP solutions",
            quote_original="Naale CP solve maadthini",
            state="SCHEDULED",
            category="study"
        )
        self.c2 = Commitment(
            user_id="user_closeout",
            text_en="Read system design chapter",
            quote_original="Read system design",
            state="SCHEDULED",
            category="study"
        )
        self.store.create_commitment(self.c1)
        self.store.create_commitment(self.c2)

    def tearDown(self):
        if os.path.exists(self.temp_db.name):
            os.unlink(self.temp_db.name)

    def test_closeout_completed_task(self):
        reviews = [
            CloseOutItemReview(commitment_id=self.c1.id, status="done")
        ]
        summary = asyncio.run(run_closeout_session("user_closeout", reviews, store=self.store))

        self.assertEqual(summary.completed_count, 1)
        self.assertEqual(summary.missed_count, 0)

        # Verify state in DB
        c1_db = self.store.get_commitment(self.c1.id)
        self.assertEqual(c1_db.state, "DONE")

        # Verify events
        events = self.store.get_events(self.c1.id)
        self.assertEqual(events[-1].type, "done")

    def test_closeout_missed_task_diagnosis(self):
        reviews = [
            CloseOutItemReview(
                commitment_id=self.c2.id,
                status="missed",
                user_note="The chapter was 80 pages long and felt like an impossible mountain to finish in one sitting"
            )
        ]
        summary = asyncio.run(run_closeout_session("user_closeout", reviews, store=self.store))

        self.assertEqual(summary.completed_count, 0)
        self.assertEqual(summary.missed_count, 1)

        # Verify state transitioned: SCHEDULED -> MISSED -> DIAGNOSED
        c2_db = self.store.get_commitment(self.c2.id)
        self.assertEqual(c2_db.state, "DIAGNOSED")
        self.assertEqual(c2_db.miss_reason, "too_big")

        # Verify diagnosis intervention
        diag = summary.diagnosed_items[0]["diagnosis"]
        self.assertEqual(diag["label"], "too_big")
        self.assertEqual(diag["intervention"]["action"], "shrink")

        # Verify event log contains both 'missed' and 'diagnosed'
        events = self.store.get_events(self.c2.id)
        types = [e.type for e in events]
        self.assertIn("missed", types)
        self.assertIn("diagnosed", types)

    def test_never_miss_twice_rule(self):
        # Set user model to simulate a miss yesterday for category 'study'
        m = self.store.get_user_model("user_closeout")
        m.consecutive_misses["study"] = 1
        self.store.save_user_model(m)

        diag = asyncio.run(diagnose_miss(
            commitment=self.c1,
            user_explanation="I was exhausted after classes",
            user_model=m
        ))

        # Must trigger never_miss_twice
        self.assertTrue(diag.never_miss_twice_triggered)

    def test_repeat_miss_woop_trigger(self):
        self.c1.defer_count = 2
        diag = asyncio.run(diagnose_miss(
            commitment=self.c1,
            user_explanation="Work ran late again",
            user_model=self.store.get_user_model("user_closeout")
        ))
        self.assertIsNotNone(diag.woop_question)
        self.assertIn("obstacle", diag.woop_question.lower())


if __name__ == "__main__":
    unittest.main()
