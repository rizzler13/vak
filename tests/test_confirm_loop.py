"""
Unit tests for Confirmation Loop & Voice Edits (§3, §6.2, §15)
"""

import sys
import asyncio
import unittest
from datetime import datetime
from pathlib import Path

# Add backend to path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

from app.models.extraction import ExtractedItem, DueInfo
from app.llm.confirm_loop import (
    format_readback,
    process_confirmation_turn,
)


class TestConfirmLoop(unittest.TestCase):

    def setUp(self):
        self.sample_items = [
            ExtractedItem(
                type="commitment",
                quote="I will write unit tests at 2pm",
                text_en="Write unit tests",
                due=DueInfo(raw="2pm", resolved_iso="2026-09-30T14:00:00+05:30"),
                confidence=0.95
            ),
            ExtractedItem(
                type="commitment",
                quote="Naale belagge 7 gantege gym ge hogtini",
                text_en="Go to gym",
                due=DueInfo(raw="7am", resolved_iso="2026-10-01T07:00:00+05:30"),
                confidence=0.90
            )
        ]

    def test_format_readback(self):
        msg = format_readback(self.sample_items, lang_hint="en")
        self.assertIn("I heard 2 things", msg)
        self.assertIn("1. Write unit tests at 2pm", msg)
        self.assertIn("2. Go to gym at 7am", msg)
        self.assertIn("Right?", msg)

    def test_affirmative_response_en(self):
        res = asyncio.run(process_confirmation_turn("Yes, that's right", self.sample_items))
        self.assertEqual(res.status, "confirmed")
        self.assertEqual(len(res.items), 2)
        self.assertIn("minimum win", res.agent_message.lower())

    def test_affirmative_response_indic(self):
        res_hi = asyncio.run(process_confirmation_turn("Haan theek hai", self.sample_items))
        self.assertEqual(res_hi.status, "confirmed")

        res_kn = asyncio.run(process_confirmation_turn("Houdu, sari", self.sample_items))
        self.assertEqual(res_kn.status, "confirmed")

    def test_rejection_response(self):
        res = asyncio.run(process_confirmation_turn("No, cancel that", self.sample_items))
        self.assertEqual(res.status, "rejected")
        self.assertEqual(len(res.items), 0)

    def test_voice_edit_time(self):
        # User says: "make gym 8pm"
        res = asyncio.run(process_confirmation_turn("make gym 8pm", self.sample_items))
        self.assertEqual(res.status, "edited")
        # Check that gym item was updated to 8pm (20:00)
        gym_item = next(it for it in res.items if "gym" in it.text_en.lower())
        self.assertEqual(gym_item.due.raw, "20:00")

    def test_item_dropping(self):
        # User says: "skip the second one"
        res = asyncio.run(process_confirmation_turn("skip the second one", self.sample_items))
        self.assertEqual(res.status, "edited")
        self.assertEqual(len(res.items), 1)
        self.assertEqual(res.items[0].text_en, "Write unit tests")


if __name__ == "__main__":
    unittest.main()
