"""
vāk — FastAPI Server

WebSocket endpoint for the voice loop.
HTTP endpoints for health check and text-based testing.
"""

import base64
import json
import logging
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse

import httpx
from datetime import datetime, timedelta, timezone
from fastapi import Depends, FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.auth import IdentityMiddleware, require_uid, resolve_uid
from app.config import settings
from app.integrations import google_oauth
from app.llm.llm_router import LLMRouter
from app.voice.stt import get_stt_engine
from app.voice.tts import get_tts_engine
from app.voice.pipeline import VoicePipeline
from app.models.schemas import TextMessage, HealthResponse

# ── Logging ──
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(name)s] %(levelname)s — %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("vak.server")

# ── Global state (initialized on startup) ──
pipeline: VoicePipeline | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Initialize engines on server start."""
    global pipeline

    logger.info("=" * 50)
    logger.info("vāk — starting up")
    logger.info("=" * 50)

    # Check keys
    keys = settings.validate_keys()
    for name, present in keys.items():
        status = "✓" if present else "✗"
        logger.info(f"  {name}: {status}")

    # Initialize engines
    logger.info("Initializing STT engine...")
    stt = get_stt_engine()
    logger.info(f"  STT: {stt.__class__.__name__}")

    logger.info("Initializing TTS engine...")
    tts = get_tts_engine()
    logger.info(f"  TTS: {tts.__class__.__name__}")

    logger.info("Initializing LLM client...")
    llm = LLMRouter()
    logger.info("  LLM: LLMRouter initialized.")

    # Build pipeline
    pipeline = VoicePipeline(stt_engine=stt, tts_engine=tts, llm_client=llm)
    logger.info("Pipeline ready.")
    logger.info("=" * 50)

    yield  # App runs here

    # Shutdown
    logger.info("vāk — shutting down")


# ── App ──
app = FastAPI(
    title="vāk",
    description="Voice-first thinking partner",
    version="0.1.0",
    lifespan=lifespan,
)

# Verified identity on user-data routes (inner), CORS outermost
app.add_middleware(IdentityMiddleware)

# CORS — allow all local and deployed origins
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins + ["null", "*"],
    allow_origin_regex=r"^https?://.*$",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ── Root Redirect ──
@app.get("/")
async def root():
    return RedirectResponse(url="/test/")


# ── Health Check ──
@app.get("/health")
async def health():
    engines = {}
    if pipeline:
        engines["stt"] = pipeline._stt.__class__.__name__
        engines["tts"] = pipeline._tts.__class__.__name__
        engines["llm"] = "LLMRouter"
    return HealthResponse(
        status="ok" if pipeline else "not_ready",
        engines=engines,
    )


@app.get("/sessions")
async def get_sessions(uid: str | None = None):
    """List all past shifts (optionally scoped to uid)."""
    if not pipeline:
        return JSONResponse(status_code=503, content={"detail": "Service not ready"})
    sessions = await pipeline._storage.list_sessions(user_id=uid)
    return {"sessions": sessions}


@app.get("/sessions/auth-config")
async def get_auth_config():
    """Deliver public Firebase client config without committing API key in git."""
    return {
        "projectId": settings.firebase_project_id,
        "appId": settings.firebase_app_id,
        "storageBucket": settings.firebase_storage_bucket,
        "apiKey": settings.firebase_api_key,
        "authDomain": settings.firebase_auth_domain,
        "messagingSenderId": settings.firebase_messaging_sender_id,
        "measurementId": settings.firebase_measurement_id,
    }


# ── Google (per-user Calendar + Gmail) ──

@app.get("/api/v1/google/status")
async def google_status(uid: str = Depends(require_uid)):
    record = google_oauth.get_token_store().load(uid) if google_oauth.is_configured() else None
    return {
        "configured": google_oauth.is_configured(),
        "connected": bool(record),
        "email": (record or {}).get("email"),
    }


@app.get("/api/v1/google/auth_url")
async def google_auth_url(uid: str = Depends(require_uid)):
    if not google_oauth.is_configured():
        return JSONResponse(status_code=503, content={"detail": "Google is not configured on the server"})
    return {"url": google_oauth.auth_url(uid)}


@app.get("/api/v1/google/callback")
async def google_callback(state: str = "", code: str = "", error: str = ""):
    uid = google_oauth.read_state(state)
    if error or not code or not uid:
        logger.warning(f"Google OAuth callback rejected (error={error or 'bad state/code'})")
        return RedirectResponse(url="/test/?google=error")
    try:
        await google_oauth.exchange_code(uid, code)
    except Exception as e:
        logger.error(f"Google token exchange failed: {e}")
        return RedirectResponse(url="/test/?google=error")
    return RedirectResponse(url="/test/?google=connected")


@app.delete("/api/v1/google")
async def google_disconnect(uid: str = Depends(require_uid)):
    await google_oauth.disconnect(uid)
    return {"connected": False}


# ── Data Sovereignty (DPDP Act 2023) ──

@app.get("/user/export")
async def export_user_data(uid: str):
    """Export all user data (transcripts, commitments, reports, goals) in portable JSON format (§11)."""
    if not uid:
        return JSONResponse(status_code=400, content={"detail": "Missing uid parameter"})

    from app.storage.commitment_store import get_commitment_store
    store = get_commitment_store()
    comm_data = store.export_user_data(uid)

    session_data = {}
    if pipeline and pipeline._storage:
        try:
            session_data = await pipeline._storage.export_user_data(uid)
        except Exception as e:
            logger.warning(f"Session history export warning: {e}")

    return {
        "uid": uid,
        "export_timestamp": datetime.now().isoformat(),
        "sessions": session_data.get("sessions", []),
        "commitments": comm_data.get("commitments", []),
        "events": comm_data.get("events", []),
        "goals": comm_data.get("goals", []),
        "user_model": comm_data.get("user_model", {}),
    }


@app.delete("/user/data")
async def delete_user_data(uid: str):
    """Permanently delete all user transcripts, commitments, insights, and cached reports (§11)."""
    if not uid:
        return JSONResponse(status_code=400, content={"detail": "Missing uid parameter"})

    from app.storage.commitment_store import get_commitment_store
    store = get_commitment_store()
    comm_deleted = store.delete_user_data(uid)

    session_deleted = True
    if pipeline and pipeline._storage:
        try:
            session_deleted = await pipeline._storage.delete_user_data(uid)
        except Exception as e:
            logger.warning(f"Session history delete warning: {e}")
            session_deleted = False

    try:
        await google_oauth.disconnect(uid)
    except Exception as e:
        logger.warning(f"Google disconnect during purge failed: {e}")

    success = comm_deleted and session_deleted
    return {"status": "purged" if success else "partial", "uid": uid}


from datetime import datetime
from app.models.extraction import ExtractedItem, ExtractionResponse
from app.llm.extraction import extract_commitments_from_text
from app.llm.confirm_loop import format_readback, process_confirmation_turn, ConfirmDecision


class ExtractCommitmentsRequest(BaseModel):
    text: str
    reference_now: str | None = None
    lang_hint: str = "en"


class ConfirmCommitmentsRequest(BaseModel):
    user_reply: str
    pending_items: list[ExtractedItem]
    reference_now: str | None = None
    lang_hint: str = "en"


@app.post("/api/v1/commitments/extract")
async def extract_commitments_api(req: ExtractCommitmentsRequest):
    """
    Extract discrete commitments, constraints, and tasks from transcript (§6.2).
    Includes deterministic due date resolution and read-back generation.
    """
    ref_dt = None
    if req.reference_now:
        try:
            ref_dt = datetime.fromisoformat(req.reference_now)
        except Exception:
            ref_dt = None
    if ref_dt is None:
        ref_dt = datetime.now()

    llm = pipeline._llm if pipeline else None
    res = await extract_commitments_from_text(req.text, reference_now=ref_dt, llm_router=llm)
    readback = format_readback(res.items, lang_hint=req.lang_hint)
    return {
        "extraction": res.model_dump(),
        "readback": readback,
    }


@app.post("/api/v1/commitments/confirm")
async def confirm_commitments_api(req: ConfirmCommitmentsRequest):
    """
    Process user voice/text confirmation or edits to readback (§3, §15).
    Handles affirmation, partial edits, time shifts, and cancellations.
    """
    ref_dt = None
    if req.reference_now:
        try:
            ref_dt = datetime.fromisoformat(req.reference_now)
        except Exception:
            ref_dt = None
    if ref_dt is None:
        ref_dt = datetime.now()

    llm = pipeline._llm if pipeline else None
    decision = await process_confirmation_turn(
        user_reply=req.user_reply,
        pending_items=req.pending_items,
        reference_now=ref_dt,
        llm_router=llm,
    )
    return decision.model_dump()


from app.models.commitment import Commitment, CommitmentState, EventType
from app.storage.commitment_store import get_commitment_store
from app.llm.closeout import run_closeout_session, CloseOutItemReview, CloseOutSummary


class TransitionRequest(BaseModel):
    new_state: CommitmentState
    event_type: EventType | None = None
    payload: dict = Field(default_factory=dict)
    force_defer: bool = False


class CloseoutRequest(BaseModel):
    user_id: str
    reviews: list[CloseOutItemReview]


@app.get("/api/v1/commitments")
async def list_commitments_api(user_id: str, states: str | None = None, date_iso: str | None = None):
    """List commitments for a user with optional state and date filters."""
    store = get_commitment_store()
    state_list = [s.strip() for s in states.split(",")] if states else None
    items = store.list_commitments(user_id=user_id, states=state_list, date_iso=date_iso)
    return {"commitments": [it.model_dump() for it in items]}


@app.post("/api/v1/commitments")
async def create_commitment_api(commitment: Commitment):
    """Save a new commitment into persistent store."""
    store = get_commitment_store()
    saved = store.create_commitment(commitment)
    return saved.model_dump()


@app.post("/api/v1/commitments/{commitment_id}/transition")
async def transition_commitment_api(commitment_id: str, req: TransitionRequest):
    """Execute state machine transition with append-only event logging (§4)."""
    store = get_commitment_store()
    try:
        updated, event = store.update_commitment_state(
            commitment_id=commitment_id,
            new_state=req.new_state,
            event_type=req.event_type,
            payload=req.payload,
            force_defer=req.force_defer
        )
        return {"commitment": updated.model_dump(), "event": event.model_dump()}
    except KeyError as e:
        return JSONResponse(status_code=404, content={"detail": str(e)})
    except Exception as e:
        return JSONResponse(status_code=400, content={"detail": str(e)})


@app.get("/api/v1/commitments/{commitment_id}/events")
async def get_commitment_events_api(commitment_id: str):
    """Fetch complete append-only audit trail for a commitment (§4)."""
    store = get_commitment_store()
    events = store.get_events(commitment_id)
    return {"events": [ev.model_dump() for ev in events]}


@app.post("/api/v1/closeout")
async def run_closeout_api(req: CloseoutRequest):
    """
    Run evening 2-minute closeout session:
    - Closes completed blocks -> DONE
    - Diagnoses missed blocks -> MISSED -> DIAGNOSED with root causes
    - Updates user model and returns summary report (§6.6, §6.7)
    """
    store = get_commitment_store()
    llm = pipeline._llm if pipeline else None
    summary = await run_closeout_session(
        user_id=req.user_id,
        reviews=req.reviews,
        store=store,
        llm_router=llm
    )
    return summary.model_dump()


from datetime import date
from zoneinfo import ZoneInfo
from app.planner.capacity import evaluate_plan_feasibility
from app.planner.llm_sharpen import sharpen_commitments
from app.planner.scheduler import schedule_day_plan, TimeInterval, DayPlan


class GeneratePlanRequest(BaseModel):
    user_id: str
    target_date: str | None = None
    commitment_ids: list[str] | None = None
    busy_intervals: list[TimeInterval] = Field(default_factory=list)
    preferred_minimum_win_id: str | None = None


@app.post("/api/v1/planner/generate_plan")
async def generate_day_plan_api(req: GeneratePlanRequest):
    """
    Generate deterministic day plan sized to capacity (§6.4, §6.5):
    - Capacitates day against user history (min(available * 0.6, capacity_p50 * 1.2))
    - Splits tasks >50 min
    - Sharpens tasks with 2-min first steps, if-then plans, and 10-min fallbacks
    - Places blocks into free slots (peak window for hard tasks, buffers included)
    - Always marks a Minimum Win
    - Returns readback message for voice/text delivery
    """
    store = get_commitment_store()
    user_model = store.get_user_model(req.user_id)

    # Resolve target date
    if req.target_date:
        try:
            t_date = date.fromisoformat(req.target_date)
        except Exception:
            t_date = date.today()
    else:
        t_date = date.today()

    tz = ZoneInfo(user_model.timezone)
    now_dt = datetime.now(tz=tz)

    # Retrieve commitments
    if req.commitment_ids:
        commitments = [store.get_commitment(cid) for cid in req.commitment_ids]
        commitments = [c for c in commitments if c is not None]
    else:
        commitments = store.list_commitments(
            user_id=req.user_id,
            states=["CONFIRMED", "SHARPENED", "SCHEDULED"]
        )

    # Compute available minutes inside active hours
    active_span_min = (user_model.active_hours[1] - user_model.active_hours[0]) * 60
    busy_min = sum(b.duration_minutes for b in req.busy_intervals)
    available_min = max(30, active_span_min - busy_min)

    # Step 1: Feasibility & Capacity sizing
    feasibility = evaluate_plan_feasibility(
        commitments=commitments,
        user_model=user_model,
        available_minutes=available_min,
        reference_now=now_dt,
        preferred_minimum_win_id=req.preferred_minimum_win_id
    )

    # Step 2: Task Sharpening (behavioral hooks)
    llm = pipeline._llm if pipeline else None
    sharpened_hooks = await sharpen_commitments(commitments, llm_router=llm)

    # Step 3: Deterministic Slot Scheduling
    day_plan = schedule_day_plan(
        capacity_result=feasibility,
        target_date=t_date,
        active_hours=user_model.active_hours,
        busy_intervals=req.busy_intervals,
        sharpened_hooks=sharpened_hooks,
        tz_info=tz,
        buffer_min=10
    )

    return day_plan.model_dump()


from app.providers.telegram_bot import TelegramChannel
from app.providers.calendar import GoogleCalendarProvider, CalendarEvent
from app.notifications.telegram_flow import TelegramVoiceCommitmentFlow
from app.notifications.nudge_engine import NudgeEngine, evaluate_event_nudge
from app.providers.interfaces import NudgeMessage

telegram_flow = TelegramVoiceCommitmentFlow()


class NudgeTriggerRequest(BaseModel):
    user_id: str
    commitment_id: str
    today_nudge_count: int = 0
    consecutive_ignored: int = 0


@app.post("/api/v1/notifications/nudge")
async def trigger_nudge_api(req: NudgeTriggerRequest, request: Request):
    """Evaluates and dispatches an event nudge or check-in to user channel."""
    if settings.environment == "production" and (
        not settings.cron_secret or request.headers.get("x-cron-secret") != settings.cron_secret
    ):
        return JSONResponse(status_code=401, content={"detail": "Bad cron secret"})
    store = get_commitment_store()
    comm = store.get_commitment(req.commitment_id)
    if not comm:
        return JSONResponse(status_code=404, content={"detail": "Commitment not found"})
    user_model = store.get_user_model(req.user_id)
    decision = evaluate_event_nudge(
        commitment=comm,
        user_model=user_model,
        now=datetime.now(),
        today_event_nudge_count=req.today_nudge_count,
        consecutive_ignored=req.consecutive_ignored,
    )
    if decision.should_send and decision.message_text:
        ch = TelegramChannel()
        await ch.send_nudge(NudgeMessage(
            user_id=req.user_id,
            text=decision.message_text,
            commitment_id=comm.id,
            channel="telegram",
            actions=decision.actions
        ))
    return decision.model_dump()


@app.post("/api/v1/telegram/webhook")
async def telegram_webhook_api(payload: dict, request: Request):
    """
    Inbound webhook for Telegram voice notes, text messages, and inline callback queries (§4).
    """
    # Telegram echoes the secret_token given to setWebhook in this header
    if settings.environment == "production" and (
        not settings.telegram_webhook_secret
        or request.headers.get("x-telegram-bot-api-secret-token") != settings.telegram_webhook_secret
    ):
        return JSONResponse(status_code=401, content={"detail": "Bad webhook secret"})
    llm = pipeline._llm if pipeline else None
    stt = pipeline._stt if pipeline else None

    # 1. Handle callback query (inline button clicks: Done / 15m / Missed)
    if "callback_query" in payload:
        cb = payload["callback_query"]
        user_id = str(cb.get("from", {}).get("id", ""))
        data = cb.get("data", "")
        if ":" in data:
            action, comm_id = data.split(":", 1)
            reply = await telegram_flow.handle_nudge_callback(user_id, comm_id, action)
            return {"status": "ok", "action": action, "reply": reply}
        return {"status": "ok"}

    # 2. Handle message
    msg = payload.get("message", {})
    user_id = str(msg.get("from", {}).get("id", ""))

    # Voice message
    if "voice" in msg:
        file_id = msg["voice"]["file_id"]
        ch = telegram_flow.telegram
        audio_bytes = await ch.download_file_bytes(file_id)
        if audio_bytes and stt:
            transcript = await stt.transcribe(audio_bytes)
        else:
            transcript = ""

        if not transcript:
            return {"status": "empty_voice"}

        reply = await telegram_flow.handle_incoming_transcript(user_id, transcript, llm_router=llm)
        await ch.send_nudge(NudgeMessage(user_id=user_id, text=reply))
        return {"status": "transcribed", "transcript": transcript, "reply": reply}

    # Text message
    text = msg.get("text", "").strip()
    if text:
        # Check if awaiting confirmation
        session = telegram_flow._user_sessions.get(user_id)
        if session and session.get("stage") == "awaiting_confirmation":
            res = await telegram_flow.handle_confirmation_reply(user_id, text, llm_router=llm)
            ch = telegram_flow.telegram
            await ch.send_nudge(NudgeMessage(user_id=user_id, text=res["message"]))
            return {"status": "confirmed", "reply": res["message"]}
        else:
            reply = await telegram_flow.handle_incoming_transcript(user_id, text, llm_router=llm)
            ch = telegram_flow.telegram
            await ch.send_nudge(NudgeMessage(user_id=user_id, text=reply))
            return {"status": "readback", "reply": reply}

    return {"status": "ignored"}


# ── Calendar Integration Endpoints ──

class CalendarSyncRequest(BaseModel):
    user_id: str = "default_user"
    commitments: list[dict] | None = None


@app.post("/api/v1/calendar/sync")
async def sync_calendar_api(req: CalendarSyncRequest):
    """
    Syncs scheduled commitments to Google Calendar into the dedicated 'Vāk Commitments' calendar.
    Generates direct Google Calendar web links for instant one-click addition.
    """
    store = get_commitment_store()
    active = store.get_active_commitments(req.user_id)
    cal_provider = GoogleCalendarProvider()

    synced_events = []
    google_links = []

    for comm in active:
        if not comm.due_at:
            continue
        try:
            start_dt = datetime.fromisoformat(comm.due_at)
            effort_min = comm.effort_est_min or 30
            end_dt = start_dt + timedelta(minutes=effort_min)

            ev = CalendarEvent(
                id=comm.id,
                title=comm.text_en or "Vāk Commitment",
                start_time=start_dt,
                end_time=end_dt,
                description=f"{comm.quote_original or comm.text_en} | Category: {comm.category} | Managed by Vāk",
                is_tentative=comm.state != "CONFIRMED" and comm.state != "DONE",
            )
            created_ev = await cal_provider.create_event(req.user_id, ev)

            # Generate direct Google Calendar URL
            st_str = start_dt.strftime("%Y%m%dT%H%M%SZ")
            et_str = end_dt.strftime("%Y%m%dT%H%M%SZ")
            import urllib.parse
            q_text = urllib.parse.quote(f"[Vāk] {comm.text_en}")
            q_details = urllib.parse.quote(f"Commitment: {comm.quote_original or comm.text_en}\nCategory: {comm.category}\nStatus: {comm.state}")
            gcal_url = f"https://calendar.google.com/calendar/render?action=TEMPLATE&text={q_text}&dates={st_str}/{et_str}&details={q_details}"

            synced_events.append({
                "id": created_ev.id,
                "title": created_ev.title,
                "start": start_dt.isoformat(),
                "end": end_dt.isoformat(),
                "google_calendar_url": gcal_url,
            })
            google_links.append(gcal_url)
        except Exception as e:
            logger.warning(f"Error syncing commitment {comm.id} to calendar: {e}")

    return {
        "ok": True,
        "synced_count": len(synced_events),
        "events": synced_events,
        "primary_google_calendar_link": google_links[0] if google_links else None,
    }


@app.get("/api/v1/calendar/ics")
async def get_calendar_ics_api(user_id: str = "default_user"):
    """
    Returns an RFC 5545 standard .ICS iCalendar stream of scheduled commitments.
    Compatible with Apple Calendar, Google Calendar, Outlook, etc.
    """
    store = get_commitment_store()
    active = store.get_active_commitments(user_id)
    today_stamp = datetime.now().strftime("%Y%m%d")

    ics_lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Vāk//Voice Execution Partner//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        "X-WR-CALNAME:Vāk Commitments",
        "X-WR-TIMEZONE:UTC",
    ]

    for idx, c in enumerate(active):
        if not c.due_at:
            continue
        try:
            start_dt = datetime.fromisoformat(c.due_at)
            effort_min = c.effort_est_min or 30
            end_dt = start_dt + timedelta(minutes=effort_min)

            st_fmt = start_dt.strftime("%Y%m%dT%H%M%SZ")
            et_fmt = end_dt.strftime("%Y%m%dT%H%M%SZ")
            safe_summary = (c.text_en or "Vāk Commitment").replace(";", " ").replace(",", " ")
            safe_desc = (c.quote_original or c.text_en or "").replace(";", " ").replace(",", " ")

            ics_lines.extend([
                "BEGIN:VEVENT",
                f"UID:vak-{c.id or idx}-{today_stamp}@vak.local",
                f"DTSTAMP:{st_fmt}",
                f"DTSTART:{st_fmt}",
                f"DTEND:{et_fmt}",
                f"SUMMARY:[Vāk] {safe_summary}",
                f"DESCRIPTION:{safe_desc} [Category: {c.category}, Status: {c.state}]",
                f"STATUS:{'COMPLETED' if c.state == 'DONE' else 'CONFIRMED'}",
                "END:VEVENT",
            ])
        except Exception:
            continue

    ics_lines.append("END:VCALENDAR")
    ics_text = "\r\n".join(ics_lines)

    return Response(
        content=ics_text,
        media_type="text/calendar",
        headers={
            "Content-Disposition": f"attachment; filename=vak_commitments_{today_stamp}.ics"
        }
    )


# ── Notion Integration Endpoints ──

from app.providers.notion import NotionProvider


class NotionSyncRequest(BaseModel):
    user_id: str = "default_user"
    session_id: str | None = None
    api_key: str | None = None
    database_id: str | None = None
    page_id: str | None = None


@app.get("/api/v1/notion/status")
async def get_notion_status_api(user_id: str = "default_user"):
    """Check Notion integration connection status."""
    notion = NotionProvider()
    return {
        "configured": notion.is_configured,
        "database_id": bool(notion.database_id),
        "page_id": bool(notion.page_id),
    }


@app.post("/api/v1/notion/sync")
async def sync_notion_notes_api(req: NotionSyncRequest):
    """
    Syncs session notes, structured commitments, and behavioral insights to Notion.
    Resilient: When Notion API key isn't provided, exports rich Markdown to local storage.
    """
    notion = NotionProvider(api_key=req.api_key, database_id=req.database_id, page_id=req.page_id)
    store = get_commitment_store()

    # Get commitments for this user/session
    user_commitments = store.get_active_commitments(req.user_id)
    commitments_data = [c.model_dump() for c in user_commitments]

    # Get session history & insights
    history = []
    insights = None
    title = ""
    effective_session_id = req.session_id or f"daily_{datetime.now().strftime('%Y%m%d')}"

    if pipeline and req.session_id:
        try:
            sess = await pipeline.get_or_load_session(req.session_id, user_id=req.user_id)
            history = sess.history
            insights = sess.insights
            title = sess.title
        except Exception as e:
            logger.warning(f"Could not load session for Notion sync: {e}")

    result = await notion.sync_session_notes(
        session_id=effective_session_id,
        title=title or f"Vāk Execution Shift — {datetime.now().strftime('%b %d')}",
        history=history,
        commitments=commitments_data,
        insights=insights,
        user_id=req.user_id,
    )
    return result


from app.analytics.profiler import get_passive_profile_stats
from app.analytics.weekly_report import generate_weekly_report


@app.get("/api/v1/analytics/profile")
async def get_user_profile_api(user_id: str = "default_user"):
    """
    Returns passive statistics, calibrated capacity P50, multipliers, and goal hypotheses (§6.3, §6.8).
    """
    store = get_commitment_store()
    user_model = store.get_user_model(user_id)
    commitments = store.list_commitments(user_id=user_id)
    stats = get_passive_profile_stats(commitments, user_model)
    return stats.model_dump()


@app.get("/api/v1/analytics/weekly_report")
async def get_weekly_report_api(user_id: str = "default_user"):
    """
    Generates weekly Say-Do report, receipts, behavioral patterns, and testable micro-experiments (§8).
    Returns honest calibrating progress if fewer than 5 commitments exist.
    """
    store = get_commitment_store()
    user_model = store.get_user_model(user_id)
    commitments = store.list_commitments(user_id=user_id)
    report = generate_weekly_report(
        user_id=user_id,
        commitments=commitments,
        user_model=user_model,
    )
    return report.model_dump()


from app.analytics.metrics import compute_metrics_dashboard, record_token_usage


@app.get("/api/v1/analytics/metrics_dashboard")
async def get_metrics_dashboard_api(user_id: str = "default_user"):
    """
    Computes activation, retention (D1/D7/D14), north star, guardrails, and token/cost tracking (§14).
    """
    store = get_commitment_store()
    dashboard = compute_metrics_dashboard(user_id=user_id, store=store)
    return dashboard.model_dump()
class ProxyTestRequest(BaseModel):
    url: str
    method: str = "GET"
    headers: dict[str, str] = Field(default_factory=dict)
    body: str | None = None


@app.post("/sessions/proxy-test")
@app.post("/proxy-test")
async def proxy_test_endpoint(req: ProxyTestRequest):
    """
    Server-side proxy for the In-Browser API Tester.
    Bypasses browser CORS restrictions and safely validates remote endpoints.
    """
    url = req.url.strip()
    if not url:
        return JSONResponse(status_code=400, content={
            "ok": False,
            "status": 400,
            "error_type": "EMPTY_URL",
            "message": "Target URL cannot be empty.",
            "proxied": True
        })

    if not (url.startswith("http://") or url.startswith("https://")):
        url = "https://" + url

    parsed = urlparse(url)
    hostname = (parsed.hostname or "").lower()

    # Block internal metadata endpoints and cloud link-local addresses
    blocked_hosts = [
        "169.254.169.254", "169.254.170.2", "instance-data",
        "metadata.google.internal", "metadata.goog"
    ]
    if hostname in blocked_hosts or hostname.startswith("169.254."):
        return JSONResponse(status_code=403, content={
            "ok": False,
            "status": 403,
            "error_type": "SSRF_BLOCKED",
            "message": "Access to internal cloud metadata IP addresses is restricted for security.",
            "proxied": True
        })

    method = req.method.upper()
    if method not in ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"]:
        return JSONResponse(status_code=400, content={
            "ok": False,
            "status": 400,
            "error_type": "INVALID_METHOD",
            "message": f"HTTP method '{method}' is not supported.",
            "proxied": True
        })

    req_headers = {
        "User-Agent": "Vak-Terminal-API-Tester/1.0",
        "Accept": "*/*"
    }
    for k, v in req.headers.items():
        if k.lower() not in ["host", "content-length"]:
            req_headers[k] = v

    content_data = None
    if method in ["POST", "PUT", "PATCH"] and req.body:
        content_data = req.body.encode("utf-8")
        if "content-type" not in [k.lower() for k in req_headers]:
            req_headers["Content-Type"] = "application/json"

    t0 = time.perf_counter()
    try:
        async with httpx.AsyncClient(
            timeout=15.0,
            follow_redirects=True,
            verify=False
        ) as client:
            resp = await client.request(
                method=method,
                url=url,
                headers=req_headers,
                content=content_data
            )
            duration_ms = int((time.perf_counter() - t0) * 1000)

            # Limit body capture to 256KB to avoid browser freeze
            text_preview = resp.text[:256000]
            is_json = False
            try:
                parsed_json = json.loads(text_preview)
                formatted_body = json.dumps(parsed_json, indent=2)
                is_json = True
            except Exception:
                formatted_body = text_preview

            resp_headers = {
                k: v for k, v in resp.headers.items()
                if k.lower() in ["content-type", "server", "date", "content-length", "etag", "cache-control"]
            }

            return {
                "ok": resp.is_success,
                "status": resp.status_code,
                "status_text": resp.reason_phrase or ("OK" if resp.is_success else "HTTP Error"),
                "duration_ms": duration_ms,
                "headers": resp_headers,
                "body": formatted_body,
                "is_json": is_json,
                "content_type": resp.headers.get("content-type", ""),
                "proxied": True,
                "target_url": str(resp.url)
            }

    except httpx.ConnectTimeout:
        duration_ms = int((time.perf_counter() - t0) * 1000)
        return {
            "ok": False,
            "status": 504,
            "status_text": "GATEWAY TIMEOUT",
            "duration_ms": duration_ms,
            "error_type": "CONNECT_TIMEOUT",
            "message": f"Connection to {hostname} timed out after 15 seconds. The remote server is unresponsive.",
            "proxied": True,
            "target_url": url
        }
    except httpx.ReadTimeout:
        duration_ms = int((time.perf_counter() - t0) * 1000)
        return {
            "ok": False,
            "status": 504,
            "status_text": "READ TIMEOUT",
            "duration_ms": duration_ms,
            "error_type": "READ_TIMEOUT",
            "message": f"Connected to {hostname}, but reading the response timed out after 15 seconds.",
            "proxied": True,
            "target_url": url
        }
    except httpx.ConnectError:
        duration_ms = int((time.perf_counter() - t0) * 1000)
        return {
            "ok": False,
            "status": 502,
            "status_text": "BAD GATEWAY",
            "duration_ms": duration_ms,
            "error_type": "CONNECT_ERROR",
            "message": f"Could not establish connection to {hostname}. Verify the domain exists, DNS is resolving, and port is open.",
            "proxied": True,
            "target_url": url
        }
    except httpx.InvalidURL as e:
        return {
            "ok": False,
            "status": 400,
            "status_text": "INVALID URL",
            "duration_ms": 0,
            "error_type": "INVALID_URL",
            "message": f"Malformed URL: {str(e)}",
            "proxied": True,
            "target_url": url
        }
    except Exception as e:
        duration_ms = int((time.perf_counter() - t0) * 1000)
        logger.warning(f"Proxy test error for {url}: {e}")
        return {
            "ok": False,
            "status": 500,
            "status_text": "PROXY FAILURE",
            "duration_ms": duration_ms,
            "error_type": "UNEXPECTED_ERROR",
            "message": f"Unexpected proxy execution error: {str(e)}",
            "proxied": True,
            "target_url": url
        }


@app.get("/sessions/{session_id}")
async def get_session_details(session_id: str, uid: str | None = None):
    """Load details of a specific shift."""
    if not pipeline:
        return JSONResponse(status_code=503, content={"detail": "Service not ready"})
    try:
        session = await pipeline.get_or_load_session(session_id, user_id=uid)
        return {
            "session_id": session_id,
            "history": session.history,
            "insights": session.insights
        }
    except Exception as e:
        logger.error(f"Failed to load session {session_id}: {e}")
        return JSONResponse(status_code=404, content={"detail": f"Session {session_id} not found"})


@app.get("/sessions/{session_id}/report")
async def get_session_report(session_id: str, uid: str | None = None):
    """Fetch cached cognitive focus report or generate one dynamically."""
    if not pipeline:
        return JSONResponse(status_code=503, content={"detail": "Service not ready"})
    try:
        # 1. Try to load cached report from S3
        cached_report = await pipeline._storage.load_report(session_id, user_id=uid)
        if cached_report:
            logger.info(f"Loaded cached report for session {session_id} from S3.")
            return cached_report

        # 2. Not cached - generate report from history
        session = await pipeline.get_or_load_session(session_id, user_id=uid)
        if not session.history:
            return JSONResponse(
                status_code=400,
                content={"detail": "Cannot generate report for empty session history"}
            )
        
        logger.info(f"Generating new focus report for session {session_id}...")
        report = await pipeline._llm.generate_session_report(session.history)
        
        # 3. Cache it in S3
        await pipeline._storage.save_report(session_id, report, user_id=uid)
        
        return report
    except Exception as e:
        logger.error(f"Failed to get report for session {session_id}: {e}", exc_info=True)
        return JSONResponse(
            status_code=500,
            content={"detail": f"Failed to generate report: {str(e)}"}
        )


# ── WebSocket Voice Endpoint ──
@app.websocket("/ws/voice")
async def voice_websocket(
    ws: WebSocket, session_id: str | None = None, uid: str | None = None, token: str | None = None
):
    """
    Main voice WebSocket endpoint.

    Protocol:
    1. Client connects
    2. Server sends opening ritual audio (new sessions)
    3. Client sends: {"type": "audio", "data": "<base64 wav>"}
       or:           {"type": "text", "text": "user message"}
    4. Server streams back: {"type": "audio", "data": "<base64 wav>"}
       followed by:         {"type": "done"}
    """
    await ws.accept()
    uid = await resolve_uid(token, uid)
    if settings.environment == "production" and not uid:
        await ws.send_json({"type": "error", "message": "Sign in required"})
        await ws.close(code=4401)
        return
    if not session_id:
        session_id = str(uuid.uuid4())
    logger.info(f"WebSocket connected: session {session_id[:8]} (user: {uid or 'anonymous'})")

    try:
        # Pre-load session and send initial data to client
        session = await pipeline.get_or_load_session(session_id, user_id=uid)
        await ws.send_json({
            "type": "session_init",
            "history": session.history,
            "insights": session.insights,
            "action_plan": session.action_plan,
        })

        # Define on_meta helper to stream metadata to WebSocket
        async def on_meta(meta: dict):
            try:
                await ws.send_json(meta)
            except Exception as e:
                logger.error(f"Failed to send metadata: {e}")

        # ── Conversation Loop ──
        while True:
            raw = await ws.receive_text()
            msg = json.loads(raw)

            if msg["type"] == "opening":
                # Explicit opt-in opening prompt request
                opening_audio = await pipeline.get_opening(session_id)
                if opening_audio:
                    opening_text = ""
                    for item in reversed(session.history):
                        if item.get("role") == "assistant":
                            opening_text = item.get("content", "")
                            break
                    if opening_text:
                        await on_meta({"type": "transcript", "role": "assistant", "text": opening_text})
                    await ws.send_json({
                        "type": "audio",
                        "data": base64.b64encode(opening_audio).decode(),
                    })
                    await ws.send_json({"type": "done"})

            if msg["type"] == "audio":
                # Audio bytes from client
                audio_bytes = base64.b64decode(msg["data"])
                async for chunk in pipeline.process(audio_bytes, session_id, on_meta=on_meta, user_id=uid):
                    if chunk and len(chunk) > 0:
                        await ws.send_json({
                            "type": "audio",
                            "data": base64.b64encode(chunk).decode(),
                        })
                await ws.send_json({"type": "done"})

            elif msg["type"] == "text":
                # Text from client (STT done client-side or typed)
                user_text = msg["text"]
                async for chunk in pipeline.process_text(user_text, session_id, on_meta=on_meta, user_id=uid):
                    if chunk and len(chunk) > 0:
                        await ws.send_json({
                            "type": "audio",
                            "data": base64.b64encode(chunk).decode(),
                        })
                await ws.send_json({"type": "done"})

            elif msg["type"] == "ping":
                await ws.send_json({"type": "pong"})

    except WebSocketDisconnect:
        logger.info(f"WebSocket disconnected: session {session_id[:8]}")
    except Exception as e:
        logger.error(f"WebSocket error: {e}", exc_info=True)
        try:
            await ws.close()
        except Exception:
            pass


class NoCacheStaticFiles(StaticFiles):
    async def get_response(self, path: str, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
        return response


# ── Serve web test client ──
_web_test_dir = Path(__file__).resolve().parent.parent.parent / settings.web_dir
if _web_test_dir.exists():
    app.mount("/test", NoCacheStaticFiles(directory=str(_web_test_dir), html=True), name="web_test")
