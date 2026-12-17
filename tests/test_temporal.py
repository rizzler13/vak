"""
Unit tests for Deterministic Temporal Resolver (§6.1, §6.2)
"""

import sys
import unittest
from datetime import datetime
from zoneinfo import ZoneInfo
from pathlib import Path

# Add backend to path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

from app.llm.temporal import (
    disambiguate_hindi_kal,
    extract_clock_time,
    resolve_due_date,
)


class TestTemporalResolver(unittest.TestCase):

    def setUp(self):
        # Reference: Wednesday, Sep 30, 2026, 10:00 AM IST
        self.ref_now = datetime(2026, 9, 30, 10, 0, 0, tzinfo=ZoneInfo("Asia/Kolkata"))

    def test_hindi_kal_past(self):
        # "Kal maine report submit kar diya tha"
        dirn, amb = disambiguate_hindi_kal("kal", "Kal maine report submit kar diya tha")
        self.assertEqual(dirn, "yesterday")
        self.assertFalse(amb)

    def test_hindi_kal_future(self):
        # "Kal subah main presentation deliver karunga"
        dirn, amb = disambiguate_hindi_kal("kal", "Kal subah main presentation deliver karunga")
        self.assertEqual(dirn, "tomorrow")
        self.assertFalse(amb)

    def test_hindi_kal_ambiguous(self):
        # "Kal milte hain"
        dirn, amb = disambiguate_hindi_kal("kal", "Kal milte hain")
        self.assertTrue(amb)

    def test_kannada_naale(self):
        # "Naale belagge 7 gantege gym ge hogtini"
        iso_str, amb = resolve_due_date("naale belagge 7 gantege", "Naale belagge 7 gantege gym ge hogtini", self.ref_now)
        self.assertIsNotNone(iso_str)
        dt = datetime.fromisoformat(iso_str)
        # Should be tomorrow (Oct 1, 2026) at 7:00 AM
        self.assertEqual(dt.day, 1)
        self.assertEqual(dt.month, 10)
        self.assertEqual(dt.hour, 7)
        self.assertEqual(dt.minute, 0)
        self.assertFalse(amb)

    def test_kannada_ivattu(self):
        # "Ivattu rathri 9 gantege assignment submit maadbeku"
        iso_str, amb = resolve_due_date("ivattu rathri 9 gantege", "Ivattu rathri 9 gantege", self.ref_now)
        self.assertIsNotNone(iso_str)
        dt = datetime.fromisoformat(iso_str)
        # Should be today (Sep 30, 2026) at 21:00 (9pm)
        self.assertEqual(dt.day, 30)
        self.assertEqual(dt.month, 9)
        self.assertEqual(dt.hour, 21)

    def test_clock_extraction(self):
        self.assertEqual(extract_clock_time("4pm"), (16, 0))
        self.assertEqual(extract_clock_time("4:30 pm"), (16, 30))
        self.assertEqual(extract_clock_time("10am"), (10, 0))
        self.assertEqual(extract_clock_time("9 baje"), (9, 0))
        self.assertEqual(extract_clock_time("shaam 6 baje"), (18, 0))
        self.assertEqual(extract_clock_time("ಏಳು ಗಂಟೆಗೆ"), (7, 0))
        self.assertEqual(extract_clock_time("सात बजे"), (7, 0))

    def test_today_deadline_offset(self):
        iso_str, amb = resolve_due_date("by 4pm today", "I will finish by 4pm today", self.ref_now)
        dt = datetime.fromisoformat(iso_str)
        self.assertEqual(dt.day, 30)
        self.assertEqual(dt.hour, 16)
        self.assertFalse(amb)


if __name__ == "__main__":
    unittest.main()
