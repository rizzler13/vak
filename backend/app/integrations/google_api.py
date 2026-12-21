"""
vāk — Google Calendar & Gmail REST calls (httpx, no SDK)

Calendar: reads the primary calendar, writes only to the "Vāk" calendar the app created.
Gmail: search, read and create drafts. There is deliberately no send function.
"""

import base64
import logging
import re
from datetime import datetime
from email.message import EmailMessage
from html import unescape
from typing import Optional

import httpx

logger = logging.getLogger("vak.google")

_CAL = "https://www.googleapis.com/calendar/v3"
_GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me"
VAK_CALENDAR_SUMMARY = "Vāk Commitments"


class GoogleAPIError(RuntimeError):
    pass


async def _request(method: str, url: str, token: str, **kwargs) -> dict:
    async with httpx.AsyncClient(timeout=15.0) as client:
        res = await client.request(method, url, headers={"Authorization": f"Bearer {token}"}, **kwargs)
    if res.status_code == 204:
        return {}
    if res.status_code >= 400:
        raise GoogleAPIError(f"{res.status_code}: {res.text[:300]}")
    return res.json()


# ── Calendar ──

def _event_summary(item: dict, calendar: str) -> dict:
    start, end = item.get("start", {}), item.get("end", {})
    return {
        "id": item.get("id"),
        "title": item.get("summary", "(no title)"),
        "start": start.get("dateTime") or start.get("date"),
        "end": end.get("dateTime") or end.get("date"),
        "all_day": "date" in start,
        "calendar": calendar,
    }


async def list_events(token: str, start: datetime, end: datetime, vak_calendar_id: Optional[str] = None) -> list[dict]:
    params = {
        "timeMin": start.isoformat(),
        "timeMax": end.isoformat(),
        "singleEvents": "true",
        "orderBy": "startTime",
        "maxResults": 50,
    }
    calendars = [("primary", "primary")] + ([(vak_calendar_id, "vak")] if vak_calendar_id else [])
    events = []
    for cal_id, label in calendars:
        try:
            data = await _request("GET", f"{_CAL}/calendars/{cal_id}/events", token, params=params)
        except GoogleAPIError as e:
            if label == "vak":
                continue
            raise
        events += [_event_summary(i, label) for i in data.get("items", []) if i.get("status") != "cancelled"]
    events.sort(key=lambda e: e["start"] or "")
    return events


async def create_vak_calendar(token: str, time_zone: str) -> str:
    data = await _request("POST", f"{_CAL}/calendars", token, json={
        "summary": VAK_CALENDAR_SUMMARY,
        "description": "Blocks scheduled by Vāk.",
        "timeZone": time_zone,
    })
    return data["id"]


async def create_event(token: str, calendar_id: str, title: str, start: datetime, end: datetime, description: str = "") -> dict:
    data = await _request("POST", f"{_CAL}/calendars/{calendar_id}/events", token, json={
        "summary": title,
        "description": description or "Scheduled by Vāk",
        "start": {"dateTime": start.isoformat()},
        "end": {"dateTime": end.isoformat()},
    })
    return {"id": data["id"], "link": data.get("htmlLink", "")}


async def delete_event(token: str, calendar_id: str, event_id: str):
    await _request("DELETE", f"{_CAL}/calendars/{calendar_id}/events/{event_id}", token)


# ── Gmail ──

def _headers(payload: dict) -> dict:
    return {h["name"].lower(): h["value"] for h in payload.get("headers", [])}


def _plain_body(payload: dict) -> str:
    """Best-effort text body: prefer text/plain, fall back to stripped HTML."""
    def walk(part: dict, mime: str) -> Optional[str]:
        if part.get("mimeType") == mime and part.get("body", {}).get("data"):
            return base64.urlsafe_b64decode(part["body"]["data"]).decode("utf-8", errors="replace")
        for sub in part.get("parts", []) or []:
            found = walk(sub, mime)
            if found:
                return found
        return None

    text = walk(payload, "text/plain")
    if text is None:
        html = walk(payload, "text/html") or ""
        text = unescape(re.sub(r"<[^>]+>", " ", re.sub(r"(?is)<(script|style).*?</\1>", " ", html)))
    return re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \t]+", " ", text)).strip()


async def gmail_search(token: str, query: str, max_results: int = 5) -> list[dict]:
    data = await _request("GET", f"{_GMAIL}/messages", token, params={"q": query, "maxResults": max_results})
    results = []
    for m in data.get("messages", []):
        msg = await _request("GET", f"{_GMAIL}/messages/{m['id']}", token, params={
            "format": "metadata", "metadataHeaders": ["From", "To", "Subject", "Date"],
        })
        h = _headers(msg.get("payload", {}))
        results.append({
            "id": msg["id"],
            "thread_id": msg.get("threadId"),
            "from": h.get("from", ""),
            "subject": h.get("subject", ""),
            "date": h.get("date", ""),
            "snippet": unescape(msg.get("snippet", "")),
        })
    return results


async def gmail_read(token: str, message_id: str, max_chars: int = 4000) -> dict:
    msg = await _request("GET", f"{_GMAIL}/messages/{message_id}", token, params={"format": "full"})
    payload = msg.get("payload", {})
    h = _headers(payload)
    return {
        "id": msg["id"],
        "thread_id": msg.get("threadId"),
        "from": h.get("from", ""),
        "to": h.get("to", ""),
        "subject": h.get("subject", ""),
        "date": h.get("date", ""),
        "body": _plain_body(payload)[:max_chars],
    }


async def gmail_create_draft(token: str, to: str, subject: str, body: str, reply_to_id: Optional[str] = None) -> dict:
    """Creates a draft in the user's mailbox. Never sends."""
    msg = EmailMessage()
    msg.set_content(body)
    draft_message: dict = {}

    if reply_to_id:
        original = await _request("GET", f"{_GMAIL}/messages/{reply_to_id}", token, params={
            "format": "metadata", "metadataHeaders": ["From", "Reply-To", "Subject", "Message-ID", "References"],
        })
        h = _headers(original.get("payload", {}))
        to = to or h.get("reply-to") or h.get("from", "")
        original_subject = h.get("subject", "")
        subject = subject or (original_subject if original_subject.lower().startswith("re:") else f"Re: {original_subject}")
        if h.get("message-id"):
            msg["In-Reply-To"] = h["message-id"]
            msg["References"] = (h.get("references", "") + " " + h["message-id"]).strip()
        draft_message["threadId"] = original.get("threadId")

    msg["To"] = to
    msg["Subject"] = subject
    draft_message["raw"] = base64.urlsafe_b64encode(msg.as_bytes()).decode()

    data = await _request("POST", f"{_GMAIL}/drafts", token, json={"message": draft_message})
    return {"draft_id": data["id"], "to": to, "subject": subject, "link": "https://mail.google.com/mail/u/0/#drafts"}
