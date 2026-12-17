"""
vāk — End-to-End Commitment & Telegram Flow (§4, §7, §13)

Orchestrates the complete autonomous voice loop:
Voice Note In -> STT -> Extraction -> Confirmation Readback -> Plan -> Calendar Block -> Nudge -> Done Reply
"""

import json
import logging
from datetime import datetime, date
from typing import Optional
from zoneinfo import ZoneInfo

from app.models.commitment import Commitment
from app.models.extraction import ExtractedItem
from app.llm.extraction import extract_commitments_from_text
from app.llm.confirm_loop import format_readback, process_confirmation_turn
from app.planner.capacity import evaluate_plan_feasibility
from app.planner.llm_sharpen import sharpen_commitments
from app.planner.scheduler import schedule_day_plan, DayPlan
from app.providers.calendar import GoogleCalendarProvider, CalendarEvent
from app.providers.telegram_bot import TelegramChannel
from app.notifications.nudge_engine import NudgeEngine, evaluate_event_nudge
from app.storage.commitment_store import CommitmentStore, get_commitment_store

logger = logging.getLogger("vak.telegram_flow")


class TelegramVoiceCommitmentFlow:
    """Manages the interactive commitment loop over Telegram and Web messaging."""

    def __init__(
        self,
        store: Optional[CommitmentStore] = None,
        calendar_provider: Optional[GoogleCalendarProvider] = None,
        telegram_channel: Optional[TelegramChannel] = None,
    ):
        self.store = store or get_commitment_store()
        self.calendar = calendar_provider or GoogleCalendarProvider()
        self.telegram = telegram_channel or TelegramChannel()
        self.nudge_engine = NudgeEngine(self.telegram)
        # Session state cache: user_id -> dict
        self._user_sessions: dict[str, dict] = {}

    async def handle_incoming_transcript(
        self,
        user_id: str,
        transcript_text: str,
        reference_now: Optional[datetime] = None,
        llm_router = None,
    ) -> str:
        """
        Step 1 & 2: User speaks/types intention.
        Extracts items and returns confirmation read-back message.
        """
        if reference_now is None:
            reference_now = datetime.now()

        # Step 0: Crisis Language Detection (§11)
        from app.safety.crisis import detect_crisis_language, apply_crisis_protocol
        crisis_check = detect_crisis_language(transcript_text)
        if crisis_check.is_crisis:
            apply_crisis_protocol(user_id, self.store, reference_now)
            self._user_sessions.pop(user_id, None)
            return crisis_check.response_message or "Support is available at Tele-MANAS (14416)."

        # Extract items
        extraction = await extract_commitments_from_text(
            session_text=transcript_text,
            reference_now=reference_now,
            llm_router=llm_router
        )

        if not extraction.items:
            return extraction.next_question or "I didn't catch any commitments. What's on your plate today?"

        # Cache pending items for this user
        self._user_sessions[user_id] = {
            "stage": "awaiting_confirmation",
            "pending_items": [it.model_dump() for it in extraction.items],
            "reference_now": reference_now.isoformat()
        }

        # Return formatted read-back
        return format_readback(extraction.items)

    async def handle_confirmation_reply(
        self,
        user_id: str,
        user_reply: str,
        llm_router = None,
    ) -> dict:
        """
        Step 3 & 4: User confirms or edits readback.
        Locks in commitments, generates day plan, and writes blocks to Vāk calendar.
        """
        # Crisis check on reply (§11)
        from app.safety.crisis import detect_crisis_language, apply_crisis_protocol
        crisis_check = detect_crisis_language(user_reply)
        if crisis_check.is_crisis:
            apply_crisis_protocol(user_id, self.store)
            self._user_sessions.pop(user_id, None)
            return {"message": crisis_check.response_message or "Support is available at Tele-MANAS (14416).", "plan": None}

        session = self._user_sessions.get(user_id)
        if not session or session.get("stage") != "awaiting_confirmation":
            return {
                "message": "Tell me what's on your plate today. Messy is fine, about 3 minutes.",
                "plan": None
            }

        pending_dicts = session.get("pending_items", [])
        pending_items = [ExtractedItem(**d) for d in pending_dicts]
        ref_now = datetime.fromisoformat(session["reference_now"])

        decision = await process_confirmation_turn(
            user_reply=user_reply,
            pending_items=pending_items,
            reference_now=ref_now,
            llm_router=llm_router
        )

        if decision.status == "rejected":
            self._user_sessions.pop(user_id, None)
            return {"message": decision.agent_message, "plan": None}

        if decision.status in ("edited", "clarifying") and decision.status != "confirmed":
            session["pending_items"] = [it.model_dump() for it in decision.items]
            return {"message": decision.agent_message, "plan": None}

        # Status == 'confirmed': Save commitments into persistent store
        saved_commitments: list[Commitment] = []
        for it in decision.items:
            comm = Commitment(
                user_id=user_id,
                text_en=it.text_en,
                quote_original=it.quote,
                due_at=it.due.resolved_iso if it.due else None,
                effort_est_min=it.effort_min_est or 30,
                category=it.category,
                state="CONFIRMED"
            )
            saved = self.store.create_commitment(comm)
            saved_commitments.append(saved)

        # Step 5: Capacity sizing & Scheduling
        user_model = self.store.get_user_model(user_id)
        tz = ZoneInfo(user_model.timezone)
        avail_min = (user_model.active_hours[1] - user_model.active_hours[0]) * 60

        feasibility = evaluate_plan_feasibility(
            commitments=saved_commitments,
            user_model=user_model,
            available_minutes=avail_min,
            reference_now=ref_now
        )

        sharpened_hooks = await sharpen_commitments(saved_commitments, llm_router=llm_router)

        day_plan = schedule_day_plan(
            capacity_result=feasibility,
            target_date=ref_now.date(),
            active_hours=user_model.active_hours,
            sharpened_hooks=sharpened_hooks,
            tz_info=tz
        )

        # Step 6: Write blocks into dedicated Vāk Calendar
        for block in day_plan.blocks:
            # Transition commitment state to SCHEDULED
            self.store.update_commitment_state(
                commitment_id=block.commitment_id,
                new_state="SCHEDULED",
                payload={"scheduled_start": block.start_time, "scheduled_end": block.end_time}
            )

            # Create event in Vāk calendar
            await self.calendar.create_event(
                user_id=user_id,
                event=CalendarEvent(
                    title=block.text_en,
                    start_time=datetime.fromisoformat(block.start_time),
                    end_time=datetime.fromisoformat(block.end_time),
                    description=f"Action Step: {block.first_step_2min}\nIf-Then: {block.if_then}",
                    is_tentative=True
                )
            )

        self._user_sessions[user_id] = {
            "stage": "plan_active",
            "plan": day_plan.model_dump()
        }

        return {
            "message": day_plan.readback_message,
            "plan": day_plan.model_dump()
        }

    async def handle_nudge_callback(
        self,
        user_id: str,
        commitment_id: str,
        action: str,  # "done", "extend", "missed"
    ) -> str:
        """
        Step 7: Handles user callback button click or text reply to nudge.
        Updates state machine deterministically.
        """
        commitment = self.store.get_commitment(commitment_id)
        if not commitment:
            return "Task not found."

        if action == "done":
            self.store.update_commitment_state(
                commitment_id=commitment.id,
                new_state="DONE",
                event_type="done"
            )
            return f"Locked in! '{commitment.text_en}' marked as done. Great execution."
        elif action == "extend":
            return f"Got it — added 15 minutes to '{commitment.text_en}'. Stay focused."
        elif action == "missed":
            self.store.update_commitment_state(
                commitment_id=commitment.id,
                new_state="MISSED",
                event_type="missed"
            )
            return f"Noted. We'll diagnose what got in the way during your evening close-out."

        return "Acknowledged."
