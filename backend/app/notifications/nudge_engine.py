"""
vāk — Nudge Engine & Backoff Policy (§7)

Rules:
1. Rituals (morning brief, evening closeout) are opt-in and user-timed.
2. Event nudges: max 2/day on top of rituals (TUNABLE). Days 1-3 use 1 nudge.
3. Quiet hours are hard limits (default 22:00 - 07:00).
4. Backoff:
   - 2 ignored nudges on same item -> ask "Stop nagging on this?"
   - Ignored ritual 3 days running -> ask whether to change time or pause.
   - "Not today" snoozes everything for 24 hours.
5. Intensity presets:
   - gentle: reminders only
   - firm: reminders + check-ins
   - blunt: reminders + check-ins + receipts-style pushback
6. Notifications are short and neutral. Pushback lives inside sessions, not notifications.
"""

from datetime import datetime, time, timedelta
from typing import Optional, Literal
from pydantic import BaseModel, Field

from app.models.commitment import Commitment, UserModel
from app.providers.interfaces import MessageChannel, NudgeMessage
from app.config import settings


class NudgeDecision(BaseModel):
    should_send: bool
    reason: str
    message_text: Optional[str] = None
    nudge_type: Literal["morning_brief", "moment_of_action", "check_in", "evening_closeout", "backoff_question"] = "moment_of_action"
    actions: list[str] = ["Done", "15m More", "Missed"]


def is_in_quiet_hours(current_time: time, quiet_hours: tuple[int, int] = (22, 7)) -> bool:
    """
    Evaluates if current_time falls within quiet hours.
    Handles overnight spans (e.g. 22:00 to 07:00).
    """
    q_start, q_end = quiet_hours
    if q_start > q_end:
        # Spans midnight: e.g. 22:00 to 07:00
        return current_time.hour >= q_start or current_time.hour < q_end
    else:
        return q_start <= current_time.hour < q_end


def evaluate_event_nudge(
    commitment: Commitment,
    user_model: UserModel,
    now: datetime,
    today_event_nudge_count: int,
    consecutive_ignored: int = 0,
    session_count: int = 5,
    is_vacation_mode: bool = False,
) -> NudgeDecision:
    """
    Evaluates whether an event nudge should be dispatched according to §7 policy.
    """
    # 0. Safety / Crisis suspension (§11)
    if user_model.suspend_nudges_until and now.isoformat() < user_model.suspend_nudges_until:
        return NudgeDecision(should_send=False, reason="Nudges suspended under safety/crisis protocol")

    # 1. Vacation Mode
    if is_vacation_mode:
        return NudgeDecision(should_send=False, reason="Vacation mode active")

    # 2. Quiet Hours (hard limit)
    if is_in_quiet_hours(now.time(), user_model.quiet_hours):
        return NudgeDecision(should_send=False, reason="Quiet hours active")

    # 3. State check: Only confirmed/scheduled tasks with time
    if commitment.state not in ("SCHEDULED", "IN_WINDOW"):
        return NudgeDecision(should_send=False, reason=f"Commitment in state '{commitment.state}' not eligible for event nudge")

    # 4. Backoff check: 2 ignored nudges on same item (§7)
    if consecutive_ignored >= 2:
        return NudgeDecision(
            should_send=True,
            reason="Backoff triggered after 2 ignored nudges",
            message_text=f"I noticed you haven't responded on '{commitment.text_en}'. Stop nagging on this?",
            nudge_type="backoff_question",
            actions=["Stop Nagging", "Keep Reminding"]
        )

    # 5. Daily event cap check (max 2/day; 1/day for days 1-3)
    max_nudges = 1 if session_count <= 3 else settings.nudge_max_daily_events
    if today_event_nudge_count >= max_nudges:
        return NudgeDecision(should_send=False, reason=f"Daily event nudge cap reached ({today_event_nudge_count}/{max_nudges})")

    # 6. Gentle intensity check: gentle receives reminders only, skips check-ins
    intensity = user_model.nudge_intensity
    if intensity == "gentle" and commitment.state == "IN_WINDOW":
        return NudgeDecision(should_send=False, reason="Gentle intensity skips end-of-block check-ins")

    # 7. Formulate Short, Neutral Notification (§7)
    if commitment.state == "SCHEDULED":
        # ~10 min before block: Prompt at moment of action
        step_part = f" First 2-min step: {commitment.first_step}." if commitment.first_step else ""
        if_then_part = f" ({commitment.if_then})" if commitment.if_then else ""
        msg = f"Starting soon: {commitment.text_en}.{step_part}{if_then_part}"
        return NudgeDecision(
            should_send=True,
            reason="Moment of action prompt",
            message_text=msg,
            nudge_type="moment_of_action",
            actions=["Start Now", "15m Later"]
        )
    else:
        # IN_WINDOW check-in
        msg = f"Done with '{commitment.text_en}'? ✅ Done / ⏱ 15m / ❌ Missed"
        return NudgeDecision(
            should_send=True,
            reason="Post-block check-in",
            message_text=msg,
            nudge_type="check_in",
            actions=["Done", "15m More", "Missed"]
        )


class NudgeEngine:
    """Orchestrates outbound nudges across user channels (Telegram, Web Push)."""

    def __init__(self, message_channel: MessageChannel):
        self.channel = message_channel

    async def dispatch_nudge(
        self,
        user_id: str,
        commitment: Commitment,
        user_model: UserModel,
        today_nudge_count: int = 0,
        consecutive_ignored: int = 0,
        now: Optional[datetime] = None,
    ) -> Optional[NudgeDecision]:
        """Evaluates and dispatches nudge if policy permits."""
        if now is None:
            now = datetime.now()

        decision = evaluate_event_nudge(
            commitment=commitment,
            user_model=user_model,
            now=now,
            today_event_nudge_count=today_nudge_count,
            consecutive_ignored=consecutive_ignored,
        )

        if decision.should_send and decision.message_text:
            nudge_msg = NudgeMessage(
                user_id=user_id,
                text=decision.message_text,
                commitment_id=commitment.id,
                channel="telegram",
                actions=decision.actions
            )
            success = await self.channel.send_nudge(nudge_msg)
            if success:
                return decision

        return decision
