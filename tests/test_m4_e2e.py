"""
End-to-End Acceptance Tests for Milestone 4 (§4, §7, §13)

Acceptance Criteria:
"A new user goes voice -> plan -> calendar block -> nudge -> done reply, end to end, with no manual steps"
"""

import sys
import unittest
import asyncio
import tempfile
import os
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo
from pathlib import Path

# Add backend to path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

from app.models.commitment import Commitment, UserModel
from app.providers.calendar import GoogleCalendarProvider, CalendarEvent
from app.providers.telegram_bot import TelegramChannel
from app.notifications.nudge_engine import (
    NudgeEngine,
    evaluate_event_nudge,
    is_in_quiet_hours,
)
from app.notifications.telegram_flow import TelegramVoiceCommitmentFlow
from app.storage.commitment_store import CommitmentStore


class TestMilestone4E2E(unittest.TestCase):

    def setUp(self):
        self.tz = ZoneInfo("Asia/Kolkata")
        self.temp_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.temp_db.close()
        self.store = CommitmentStore(db_path=self.temp_db.name)
        self.calendar = GoogleCalendarProvider()
        self.telegram = TelegramChannel()
        self.flow = TelegramVoiceCommitmentFlow(
            store=self.store,
            calendar_provider=self.calendar,
            telegram_channel=self.telegram
        )

    def tearDown(self):
        if os.path.exists(self.temp_db.name):
            os.unlink(self.temp_db.name)

    def test_calendar_safety_rules(self):
        """Verify calendar writes exclusively to dedicated Vāk calendar."""
        cal_ev = CalendarEvent(
            title="Focus Block",
            start_time=datetime(2026, 10, 1, 10, 0, tzinfo=self.tz),
            end_time=datetime(2026, 10, 1, 11, 0, tzinfo=self.tz),
            is_tentative=True
        )
        created = asyncio.run(self.calendar.create_event("user_test", cal_ev))
        self.assertIn("vak_cal", created.calendar_id)
        self.assertTrue(created.title.startswith("[Tentative]"))

    def test_nudge_policy_quiet_hours(self):
        """Verify quiet hours block event nudges."""
        night_time = time(23, 30)  # 11:30 PM (inside 22:00 - 07:00)
        self.assertTrue(is_in_quiet_hours(night_time, (22, 7)))

        day_time = time(14, 0)  # 2:00 PM
        self.assertFalse(is_in_quiet_hours(day_time, (22, 7)))

    def test_nudge_policy_daily_cap_and_backoff(self):
        """Verify daily event cap (max 2/day) and backoff after 2 ignored nudges."""
        user = UserModel(user_id="u_nudge", quiet_hours=(23, 6))
        comm = Commitment(user_id="u_nudge", text_en="Study stats", quote_original="Study", state="SCHEDULED")

        now = datetime(2026, 10, 1, 14, 0)

        # First nudge: Should send
        d1 = evaluate_event_nudge(comm, user, now, today_event_nudge_count=0)
        self.assertTrue(d1.should_send)

        # Exceed daily cap: Should not send
        d2 = evaluate_event_nudge(comm, user, now, today_event_nudge_count=2)
        self.assertFalse(d2.should_send)
        self.assertIn("cap reached", d2.reason)

        # Backoff: 2 ignored nudges triggers 'Stop nagging on this?'
        d3 = evaluate_event_nudge(comm, user, now, today_event_nudge_count=0, consecutive_ignored=2)
        self.assertTrue(d3.should_send)
        self.assertEqual(d3.nudge_type, "backoff_question")
        self.assertIn("Stop nagging", d3.message_text)

    def test_m4_acceptance_end_to_end_flow(self):
        """
        Acceptance Check:
        A new user goes voice -> plan -> calendar block -> nudge -> done reply, end to end, with no manual steps.
        """
        user_id = "user_e2e_new"
        ref_now = datetime(2026, 10, 1, 9, 0, 0, tzinfo=self.tz)

        # 1. Voice in: User sends intention
        speech_text = "Today at 2pm I will write the unit tests for the auth service"
        readback_msg = asyncio.run(self.flow.handle_incoming_transcript(
            user_id=user_id,
            transcript_text=speech_text,
            reference_now=ref_now
        ))

        # Agent read back what it heard
        self.assertIn("I heard 1 thing", readback_msg)
        self.assertIn("unit tests", readback_msg.lower())
        self.assertIn("Right?", readback_msg)

        # 2. Confirmation: User says 'Yes'
        result = asyncio.run(self.flow.handle_confirmation_reply(
            user_id=user_id,
            user_reply="Yes, that's right"
        ))

        # Plan generated with minimum win marked
        self.assertIsNotNone(result["plan"])
        plan = result["plan"]
        self.assertEqual(len(plan["blocks"]), 1)
        block = plan["blocks"][0]
        self.assertIn("unit tests", block["text_en"].lower())
        self.assertTrue(block["is_minimum_win"])
        self.assertIsNotNone(block["first_step_2min"])
        self.assertIsNotNone(block["if_then"])

        # 3. Calendar Block written to Vāk calendar
        stored_commitments = self.store.list_commitments(user_id=user_id, states=["SCHEDULED"])
        self.assertEqual(len(stored_commitments), 1)
        comm = stored_commitments[0]
        self.assertEqual(comm.state, "SCHEDULED")

        # 4. Nudge Engine prompts at moment of action
        user_model = self.store.get_user_model(user_id)
        nudge_decision = evaluate_event_nudge(
            commitment=comm,
            user_model=user_model,
            now=datetime(2026, 10, 1, 13, 50, tzinfo=self.tz),  # 10 min before 2pm
            today_event_nudge_count=0
        )
        self.assertTrue(nudge_decision.should_send)
        self.assertIn("Starting soon", nudge_decision.message_text)

        # 5. User replies 'Done' (via button click or message)
        reply_msg = asyncio.run(self.flow.handle_nudge_callback(
            user_id=user_id,
            commitment_id=comm.id,
            action="done"
        ))
        self.assertIn("done", reply_msg.lower())

        # State machine is now DONE, and full event log recorded!
        final_comm = self.store.get_commitment(comm.id)
        self.assertEqual(final_comm.state, "DONE")

        events = self.store.get_events(comm.id)
        event_types = [e.type for e in events]
        self.assertEqual(event_types, ["created", "scheduled", "done"])


if __name__ == "__main__":
    unittest.main()
