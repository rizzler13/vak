"""
vāk — Commitment State Machine (§4)

Implements the deterministic lifecycle state transitions and rules for commitments:
PROPOSED ─confirm→ CONFIRMED ─sharpen→ SHARPENED ─schedule→ SCHEDULED ─window opens→ IN_WINDOW
IN_WINDOW ─user says done→ DONE
IN_WINDOW ─window ends, no reply / says no→ MISSED ─diagnose→ DIAGNOSED
DIAGNOSED → SCHEDULED (renegotiated) | SHRUNK → SCHEDULED | DROPPED | PARKED
Any state → SNOOZED (user "not today") → back to previous state next day
CONFIRMED/SHARPENED with no schedule after 3 days → ask once, then PARKED

Rules:
- Every transition writes an append-only event.
- defer_count >= 3 forces a decision: schedule for real, shrink, or drop. No zombie tasks.
- Invalid transitions are rejected.
"""

from datetime import datetime
from typing import Optional, Any
from app.models.commitment import Commitment, CommitmentState, CommitmentEvent, EventType


class InvalidStateTransitionError(ValueError):
    """Raised when an illegal state machine transition is attempted."""
    pass


class DeferLimitExceededError(ValueError):
    """Raised when defer_count >= 3 forces a decisive action (drop, shrink, or schedule)."""
    pass


# Valid direct transitions map: from_state -> set of allowed to_states
VALID_TRANSITIONS: dict[CommitmentState, set[CommitmentState]] = {
    "PROPOSED": {"CONFIRMED", "DROPPED"},
    "CONFIRMED": {"SHARPENED", "SCHEDULED", "PARKED", "DROPPED", "SNOOZED"},
    "SHARPENED": {"SCHEDULED", "PARKED", "DROPPED", "SNOOZED"},
    "SCHEDULED": {"IN_WINDOW", "MISSED", "DONE", "SNOOZED", "DROPPED", "PARKED"},
    "IN_WINDOW": {"DONE", "MISSED", "SNOOZED"},
    "MISSED": {"DIAGNOSED", "DROPPED", "PARKED"},
    "DIAGNOSED": {"SCHEDULED", "DROPPED", "PARKED", "SNOOZED"},
    "SNOOZED": {"PROPOSED", "CONFIRMED", "SHARPENED", "SCHEDULED", "IN_WINDOW", "DROPPED", "PARKED"},
    "PARKED": {"CONFIRMED", "SCHEDULED", "DROPPED"},
    "DONE": set(),     # Terminal
    "DROPPED": set(),  # Terminal
}

# Event type mapping corresponding to transitions
TRANSITION_EVENT_TYPES: dict[tuple[CommitmentState, CommitmentState], EventType] = {
    ("PROPOSED", "CONFIRMED"): "confirmed",
    ("PROPOSED", "DROPPED"): "dropped",
    ("CONFIRMED", "SHARPENED"): "sharpened",
    ("CONFIRMED", "SCHEDULED"): "scheduled",
    ("CONFIRMED", "PARKED"): "parked",
    ("CONFIRMED", "DROPPED"): "dropped",
    ("CONFIRMED", "SNOOZED"): "snoozed",
    ("SHARPENED", "SCHEDULED"): "scheduled",
    ("SHARPENED", "PARKED"): "parked",
    ("SHARPENED", "DROPPED"): "dropped",
    ("SHARPENED", "SNOOZED"): "snoozed",
    ("SCHEDULED", "IN_WINDOW"): "window_opened",
    ("SCHEDULED", "DONE"): "done",
    ("SCHEDULED", "MISSED"): "missed",
    ("SCHEDULED", "SNOOZED"): "snoozed",
    ("SCHEDULED", "DROPPED"): "dropped",
    ("SCHEDULED", "PARKED"): "parked",
    ("IN_WINDOW", "DONE"): "done",
    ("IN_WINDOW", "MISSED"): "missed",
    ("IN_WINDOW", "SNOOZED"): "snoozed",
    ("MISSED", "DIAGNOSED"): "diagnosed",
    ("MISSED", "DROPPED"): "dropped",
    ("MISSED", "PARKED"): "parked",
    ("DIAGNOSED", "SCHEDULED"): "renegotiated",
    ("DIAGNOSED", "DROPPED"): "dropped",
    ("DIAGNOSED", "PARKED"): "parked",
    ("DIAGNOSED", "SNOOZED"): "snoozed",
    ("PARKED", "CONFIRMED"): "confirmed",
    ("PARKED", "SCHEDULED"): "scheduled",
    ("PARKED", "DROPPED"): "dropped",
}


def can_transition(current_state: CommitmentState, new_state: CommitmentState) -> bool:
    """Checks if a transition is legal."""
    if current_state == new_state:
        return True
    return new_state in VALID_TRANSITIONS.get(current_state, set())


def transition_commitment(
    commitment: Commitment,
    target_state: CommitmentState,
    event_type: Optional[EventType] = None,
    payload: Optional[dict[str, Any]] = None,
    force_defer: bool = False,
) -> tuple[Commitment, CommitmentEvent]:
    """
    Deterministically transitions a commitment's state and produces an immutable event record.
    Enforces the defer limit rule: defer_count >= 3 forces a decision (shrink, drop, or explicit schedule).
    """
    if payload is None:
        payload = {}

    current_state = commitment.state

    # 1. Self-transition (noop state update, record event)
    if current_state == target_state:
        event = CommitmentEvent(
            commitment_id=commitment.id,
            user_id=commitment.user_id,
            type=event_type or "scheduled",
            payload={"from_state": current_state, "to_state": target_state, **payload}
        )
        return commitment, event

    # 2. Check legality
    if not can_transition(current_state, target_state):
        raise InvalidStateTransitionError(
            f"Cannot transition commitment from state '{current_state}' to '{target_state}'."
        )

    # 3. Deferral check (§4 Rules: defer_count >= 3 forces a decision)
    # If rescheduling or snoozing a missed/diagnosed task:
    is_deferral = (
        (current_state in ("MISSED", "DIAGNOSED") and target_state in ("SCHEDULED", "SNOOZED")) or
        (current_state == "SCHEDULED" and target_state == "SNOOZED")
    )
    if is_deferral and not force_defer:
        if commitment.defer_count >= 3 and target_state != "DROPPED":
            # Force user/agent to explicitly shrink or drop
            if payload.get("action") not in ("shrink", "drop", "force_schedule"):
                raise DeferLimitExceededError(
                    f"Task '{commitment.text_en}' has been deferred {commitment.defer_count} times. "
                    f"Must shrink (<=15 min), park, or drop. No zombie tasks."
                )

    # 4. State updates
    old_state = commitment.state
    commitment.previous_state = old_state
    commitment.state = target_state
    commitment.updated_at = datetime.now().isoformat()

    if "miss_reason" in payload:
        commitment.miss_reason = payload["miss_reason"]

    if is_deferral:
        commitment.defer_count += 1

    # 5. Determine event type
    resolved_event_type = event_type
    if not resolved_event_type:
        if payload.get("action") == "shrink":
            resolved_event_type = "shrunk"
        else:
            resolved_event_type = TRANSITION_EVENT_TYPES.get((old_state, target_state), "scheduled")

    # 6. Create immutable event record
    event = CommitmentEvent(
        commitment_id=commitment.id,
        user_id=commitment.user_id,
        type=resolved_event_type,
        payload={
            "from_state": old_state,
            "to_state": target_state,
            "defer_count": commitment.defer_count,
            **payload
        }
    )

    return commitment, event
