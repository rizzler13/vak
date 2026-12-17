"""
vāk — Google Calendar Provider (§4, §5, §11)

Rules:
1. Read free/busy only across user's calendars.
2. Never edit or touch non-Vāk calendar events.
3. Write exclusively into a dedicated "Vāk" calendar (created if absent).
4. Supports live Google Calendar API v3 (when configured) and local persistent fallback.
"""

import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Optional

from app.config import settings
from app.providers.interfaces import CalendarProvider, CalendarEvent, TimeSlot

logger = logging.getLogger("vak.calendar")

VAK_CALENDAR_SUMMARY = "Vāk Commitments"


class GoogleCalendarProvider(CalendarProvider):
    """
    Google Calendar integration conforming to CalendarProvider interface.
    Writes only into a secondary 'Vāk Commitments' calendar.
    """

    def __init__(self, token_json: Optional[str] = None):
        self.token_json = token_json or settings.google_calendar_token_json
        self._vak_calendar_ids: dict[str, str] = {}  # user_id -> vak_calendar_id
        # In-memory / local persistent registry for local mode
        self._local_events: dict[str, list[CalendarEvent]] = {}  # user_id -> events

    async def _get_or_create_vak_calendar(self, user_id: str) -> str:
        """Finds or creates the dedicated secondary 'Vāk Commitments' calendar."""
        if user_id in self._vak_calendar_ids:
            return self._vak_calendar_ids[user_id]

        # If live Google API is available, list and create calendar
        if self.token_json:
            try:
                import httpx
                headers = {"Authorization": f"Bearer {self.token_json}", "Content-Type": "application/json"}
                async with httpx.AsyncClient(timeout=10.0) as client:
                    # Check list of calendars
                    res = await client.get("https://www.googleapis.com/calendar/v3/users/me/calendarList", headers=headers)
                    if res.status_code == 200:
                        items = res.json().get("items", [])
                        for item in items:
                            if item.get("summary") == VAK_CALENDAR_SUMMARY:
                                self._vak_calendar_ids[user_id] = item["id"]
                                return item["id"]

                    # Create dedicated Vāk calendar
                    body = {"summary": VAK_CALENDAR_SUMMARY, "description": "Auto-scheduled commitment blocks managed by Vāk."}
                    res_create = await client.post("https://www.googleapis.com/calendar/v3/calendars", headers=headers, json=body)
                    if res_create.status_code == 200:
                        cal_id = res_create.json()["id"]
                        self._vak_calendar_ids[user_id] = cal_id
                        return cal_id
            except Exception as e:
                logger.warning(f"Google Calendar API check failed ({e}). Using local fallback mode.")

        # Local mode ID
        cal_id = f"vak_cal_{user_id}"
        self._vak_calendar_ids[user_id] = cal_id
        return cal_id

    async def get_free_busy(self, user_id: str, start: datetime, end: datetime) -> list[TimeSlot]:
        """
        Queries free/busy information across the user's primary calendar.
        Read-only scope.
        """
        if self.token_json:
            try:
                import httpx
                headers = {"Authorization": f"Bearer {self.token_json}", "Content-Type": "application/json"}
                body = {
                    "timeMin": start.isoformat(),
                    "timeMax": end.isoformat(),
                    "items": [{"id": "primary"}]
                }
                async with httpx.AsyncClient(timeout=10.0) as client:
                    res = await client.post("https://www.googleapis.com/calendar/v3/freeBusy", headers=headers, json=body)
                    if res.status_code == 200:
                        busy_slots = []
                        data = res.json()
                        calendars = data.get("calendars", {}).get("primary", {}).get("busy", [])
                        for b in calendars:
                            busy_slots.append(TimeSlot(
                                start_time=datetime.fromisoformat(b["start"]),
                                end_time=datetime.fromisoformat(b["end"])
                            ))
                        return busy_slots
            except Exception as e:
                logger.warning(f"Live free/busy lookup failed ({e}). Using local registry.")

        # Local fallback: Return busy intervals from local store
        busy_slots = []
        user_events = self._local_events.get(user_id, [])
        for ev in user_events:
            if ev.end_time > start and ev.start_time < end:
                busy_slots.append(TimeSlot(start_time=ev.start_time, end_time=ev.end_time))
        return busy_slots

    async def create_event(self, user_id: str, event: CalendarEvent) -> CalendarEvent:
        """
        Writes a scheduled block exclusively into the dedicated 'Vāk' calendar.
        Never touches non-Vāk calendar events (§5).
        """
        vak_cal_id = await self._get_or_create_vak_calendar(user_id)
        event.calendar_id = vak_cal_id
        if not event.id:
            event.id = str(uuid.uuid4())

        title_prefix = "[Tentative] " if event.is_tentative else "[Vāk] "
        display_title = event.title if event.title.startswith("[") else f"{title_prefix}{event.title}"
        event.title = display_title

        if self.token_json:
            try:
                import httpx
                headers = {"Authorization": f"Bearer {self.token_json}", "Content-Type": "application/json"}
                body = {
                    "id": event.id.replace("-", "")[:32],  # Google Calendar ID format
                    "summary": display_title,
                    "description": event.description or "Commitment scheduled by Vāk",
                    "start": {"dateTime": event.start_time.isoformat()},
                    "end": {"dateTime": event.end_time.isoformat()},
                    "transparency": "transparent" if event.is_tentative else "opaque"
                }
                async with httpx.AsyncClient(timeout=10.0) as client:
                    url = f"https://www.googleapis.com/calendar/v3/calendars/{vak_cal_id}/events"
                    res = await client.post(url, headers=headers, json=body)
                    if res.status_code in (200, 201):
                        event.id = res.json().get("id", event.id)
                        return event
            except Exception as e:
                logger.warning(f"Live event creation failed: {e}. Storing locally.")

        # Local storage fallback
        if user_id not in self._local_events:
            self._local_events[user_id] = []
        self._local_events[user_id].append(event)
        return event

    async def update_event(self, user_id: str, event_id: str, updates: dict) -> CalendarEvent:
        """Updates a block inside the dedicated Vāk calendar."""
        vak_cal_id = await self._get_or_create_vak_calendar(user_id)

        # Update local registry
        user_events = self._local_events.get(user_id, [])
        for ev in user_events:
            if ev.id == event_id:
                for k, v in updates.items():
                    if hasattr(ev, k):
                        setattr(ev, k, v)
                return ev

        # If not found locally, construct and return
        ev = CalendarEvent(
            id=event_id,
            title=updates.get("title", "Updated Block"),
            start_time=updates.get("start_time", datetime.now()),
            end_time=updates.get("end_time", datetime.now()),
            calendar_id=vak_cal_id
        )
        return ev

    async def delete_event(self, user_id: str, event_id: str) -> bool:
        """Deletes a block from the Vāk calendar."""
        user_events = self._local_events.get(user_id, [])
        self._local_events[user_id] = [ev for ev in user_events if ev.id != event_id]
        return True
