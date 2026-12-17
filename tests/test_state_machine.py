"""
Unit tests for Commitment State Machine (§4)
"""

import sys
import unittest
from pathlib import Path

# Add backend to path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

from app.models.commitment import Commitment
from app.storage.state_machine import (
    transition_commitment,
    can_transition,
    InvalidStateTransitionError,
    DeferLimitExceededError,
)


class TestCommitmentStateMachine(unittest.TestCase):

    def setUp(self):
        self.c = Commitment(
            user_id="user_123",
            text_en="Write CP solutions",
            quote_original="Naale CP solve maadthini",
            state="PROPOSED"
        )

    def test_happy_path_transitions(self):
        # PROPOSED -> CONFIRMED
        self.c, ev1 = transition_commitment(self.c, "CONFIRMED")
        self.assertEqual(self.c.state, "CONFIRMED")
        self.assertEqual(ev1.type, "confirmed")

        # CONFIRMED -> SHARPENED
        self.c, ev2 = transition_commitment(self.c, "SHARPENED")
        self.assertEqual(self.c.state, "SHARPENED")
        self.assertEqual(ev2.type, "sharpened")

        # SHARPENED -> SCHEDULED
        self.c, ev3 = transition_commitment(self.c, "SCHEDULED")
        self.assertEqual(self.c.state, "SCHEDULED")
        self.assertEqual(ev3.type, "scheduled")

        # SCHEDULED -> IN_WINDOW
        self.c, ev4 = transition_commitment(self.c, "IN_WINDOW")
        self.assertEqual(self.c.state, "IN_WINDOW")
        self.assertEqual(ev4.type, "window_opened")

        # IN_WINDOW -> DONE
        self.c, ev5 = transition_commitment(self.c, "DONE")
        self.assertEqual(self.c.state, "DONE")
        self.assertEqual(ev5.type, "done")

    def test_miss_and_diagnose_loop(self):
        # Set up a scheduled task that enters window
        self.c.state = "IN_WINDOW"

        # IN_WINDOW -> MISSED
        self.c, ev1 = transition_commitment(self.c, "MISSED")
        self.assertEqual(self.c.state, "MISSED")
        self.assertEqual(ev1.type, "missed")

        # MISSED -> DIAGNOSED
        self.c, ev2 = transition_commitment(self.c, "DIAGNOSED", payload={"miss_reason": "too_big"})
        self.assertEqual(self.c.state, "DIAGNOSED")
        self.assertEqual(ev2.type, "diagnosed")

        # DIAGNOSED -> SCHEDULED (renegotiated)
        self.c, ev3 = transition_commitment(self.c, "SCHEDULED", payload={"action": "renegotiated"})
        self.assertEqual(self.c.state, "SCHEDULED")
        self.assertEqual(ev3.type, "renegotiated")
        self.assertEqual(self.c.defer_count, 1)

    def test_invalid_transitions_rejected(self):
        # PROPOSED cannot jump straight to DONE
        with self.assertRaises(InvalidStateTransitionError):
            transition_commitment(self.c, "DONE")

        # DONE is terminal; cannot transition anywhere
        self.c.state = "DONE"
        with self.assertRaises(InvalidStateTransitionError):
            transition_commitment(self.c, "SCHEDULED")

    def test_snooze_and_resume(self):
        self.c.state = "SCHEDULED"
        # SCHEDULED -> SNOOZED
        self.c, ev1 = transition_commitment(self.c, "SNOOZED")
        self.assertEqual(self.c.state, "SNOOZED")
        self.assertEqual(self.c.previous_state, "SCHEDULED")

        # SNOOZED -> back to SCHEDULED
        self.c, ev2 = transition_commitment(self.c, self.c.previous_state)
        self.assertEqual(self.c.state, "SCHEDULED")

    def test_defer_limit_forces_decision(self):
        # defer_count >= 3 forces a decision: shrink, drop, or explicit decision
        self.c.state = "DIAGNOSED"
        self.c.defer_count = 3

        # Ordinary reschedule fails without decision
        with self.assertRaises(DeferLimitExceededError):
            transition_commitment(self.c, "SCHEDULED")

        # Succeeds if action is shrink
        updated, ev = transition_commitment(self.c, "SCHEDULED", payload={"action": "shrink"})
        self.assertEqual(updated.state, "SCHEDULED")
        self.assertEqual(ev.type, "shrunk")


if __name__ == "__main__":
    unittest.main()
