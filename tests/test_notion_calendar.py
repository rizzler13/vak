"""
vāk — Notion Notes & Calendar Integration Tests
Tests:
1. NotionProvider: structured markdown formatting, local resilient storage, API payload generation.
2. REST Endpoints: /api/v1/notion/status, /api/v1/notion/sync.
3. REST Endpoints: /api/v1/calendar/sync, /api/v1/calendar/ics.
4. Alignment & Anti-Hallucination verification in system prompt.
"""

import unittest
from datetime import datetime
from fastapi.testclient import TestClient

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

from app.main import app
from app.config import settings
from app.providers.notion import NotionProvider
from app.providers.calendar import GoogleCalendarProvider, CalendarEvent
from app.storage.commitment_store import get_commitment_store
from app.models.commitment import Commitment
from app.llm.prompts import VAK_SYSTEM_PROMPT, get_opening_prompt


class TestNotionAndCalendarIntegration(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        self.user_id = "test_integration_user"
        self.store = get_commitment_store()

        # Seed sample commitment with scheduled time
        self.comm = Commitment(
            user_id=self.user_id,
            text_en="5-10 DSA Problems",
            quote_original="solve 5-10 dsa problems",
            state="SCHEDULED",
            due_at="2026-11-17T07:45:00",
            effort_est_min=75,
            category="study",
        )
        self.store.create_commitment(self.comm)

    def test_system_prompt_alignment_and_no_zen_hallucination(self):
        """Verify pseudo-philosophical evasion is removed from VAK_SYSTEM_PROMPT."""
        lower_prompt = VAK_SYSTEM_PROMPT.lower()
        self.assertNotIn("wu wei", lower_prompt)
        self.assertNotIn("the river doesn't push", lower_prompt)
        self.assertNotIn("productive discomfort > comfortable agreement", lower_prompt)
        self.assertIn("kannada", lower_prompt)
        self.assertIn("zero hallucinations", lower_prompt)
        self.assertIn("direct & helpful first — zero evasion", lower_prompt)
        self.assertIn("local guest mode", lower_prompt)
        self.assertIn("today page", lower_prompt)
        self.assertIn("export .ics calendar", lower_prompt)

        # Verify opening prompts are clean and not cryptic
        opening = get_opening_prompt()
        self.assertNotIn("forcing", opening.lower())

    def test_notion_provider_markdown_and_local_backup(self):
        """Verify NotionProvider generates structured markdown with action blocks and insights."""
        notion = NotionProvider()
        commitments = [self.comm.model_dump()]
        insights = {
            "recurring_avoidances": ["evening coding"],
            "emotional_triggers": ["context switching"],
            "operational_focus": "Morning deep work sprint",
        }
        history = [
            {"role": "user", "content": "Schedule my morning DSA and workout"},
            {"role": "assistant", "content": "I have blocked 07:45 to 09:00 for DSA."},
        ]

        md = notion.format_session_markdown(
            session_id="sess_12345",
            title="Morning Strategy",
            history=history,
            commitments=commitments,
            insights=insights,
        )

        self.assertIn("5-10 DSA Problems", md)
        self.assertIn("Morning deep work sprint", md)
        self.assertIn("07:45", md)
        self.assertIn("Session ID: `sess_12345`", md)

    def test_notion_api_endpoints(self):
        """Verify REST endpoints for /api/v1/notion/status and /api/v1/notion/sync."""
        res_status = self.client.get(f"/api/v1/notion/status?user_id={self.user_id}")
        self.assertEqual(res_status.status_code, 200)
        data = res_status.json()
        self.assertIn("configured", data)

        res_sync = self.client.post("/api/v1/notion/sync", json={
            "user_id": self.user_id,
            "session_id": "sess_test_sync",
        })
        self.assertEqual(res_sync.status_code, 200)
        sync_data = res_sync.json()
        self.assertTrue(sync_data.get("ok"))
        self.assertIn("local_file", sync_data)
        self.assertIn("markdown", sync_data)

    def test_calendar_api_endpoints(self):
        """Verify REST endpoints for /api/v1/calendar/sync and /api/v1/calendar/ics."""
        res_sync = self.client.post("/api/v1/calendar/sync", json={
            "user_id": self.user_id,
        })
        self.assertEqual(res_sync.status_code, 200)
        data = res_sync.json()
        self.assertTrue(data.get("ok"))
        self.assertGreaterEqual(data.get("synced_count"), 1)
        self.assertIsNotNone(data.get("primary_google_calendar_link"))
        self.assertIn("calendar.google.com", data.get("primary_google_calendar_link"))

        res_ics = self.client.get(f"/api/v1/calendar/ics?user_id={self.user_id}")
        self.assertEqual(res_ics.status_code, 200)
        self.assertIn("text/calendar", res_ics.headers.get("content-type", ""))
        self.assertIn("BEGIN:VCALENDAR", res_ics.text)
        self.assertIn("5-10 DSA Problems", res_ics.text)
        self.assertIn("END:VCALENDAR", res_ics.text)


if __name__ == "__main__":
    unittest.main()
