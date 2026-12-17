"""
vāk — Commitment, Goal, and Event Data Models (§4)

Defines data models and types for:
- Commitments and their lifecycle states
- Append-only event logs
- Goals and evidence
- User models and stats
"""

import uuid
from datetime import datetime
from typing import Literal, Optional, Any
from pydantic import BaseModel, Field


CommitmentState = Literal[
    "PROPOSED",
    "CONFIRMED",
    "SHARPENED",
    "SCHEDULED",
    "IN_WINDOW",
    "DONE",
    "MISSED",
    "DIAGNOSED",
    "SNOOZED",
    "PARKED",
    "DROPPED",
]

EventType = Literal[
    "created",
    "confirmed",
    "sharpened",
    "scheduled",
    "window_opened",
    "nudged",
    "started",
    "done",
    "missed",
    "diagnosed",
    "renegotiated",
    "shrunk",
    "snoozed",
    "parked",
    "dropped",
]

GoalStatus = Literal[
    "hypothesis",
    "active",
    "parked",
    "dropped",
    "done",
]

MissReason = Literal[
    "too_big",
    "overplanned",
    "forgot",
    "unclear_next_step",
    "low_energy",
    "avoidance",
    "external_event",
    "changed_mind",
    "unknown",
]


class CommitmentEvent(BaseModel):
    """Immutable, append-only event record for any state transition or action."""
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    commitment_id: str
    user_id: str
    type: EventType
    ts: str = Field(default_factory=lambda: datetime.now().isoformat())
    payload: dict[str, Any] = Field(default_factory=dict)


class Commitment(BaseModel):
    """Individual commitment data model (§4)."""
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    user_id: str
    goal_id: Optional[str] = None
    text_en: str
    quote_original: str
    lang: str = "en"
    state: CommitmentState = "PROPOSED"
    previous_state: Optional[CommitmentState] = None
    due_at: Optional[str] = None  # ISO 8601
    effort_est_min: Optional[int] = 30
    effort_actual_min: Optional[int] = None
    first_step: Optional[str] = None
    if_then: Optional[str] = None
    fallback_min_version: Optional[str] = None
    confidence: float = 1.0
    source_session_id: Optional[str] = None
    parent_id: Optional[str] = None
    defer_count: int = 0
    category: str = "other"  # study, work, health, social, admin, creative, other
    miss_reason: Optional[MissReason] = None
    created_at: str = Field(default_factory=lambda: datetime.now().isoformat())
    updated_at: str = Field(default_factory=lambda: datetime.now().isoformat())


class Goal(BaseModel):
    """User goal model (§4, §6.3)."""
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    user_id: str
    title: str
    status: GoalStatus = "hypothesis"
    evidence: list[dict[str, str]] = Field(default_factory=list)  # session_id + quote
    created_at: str = Field(default_factory=lambda: datetime.now().isoformat())
    updated_at: str = Field(default_factory=lambda: datetime.now().isoformat())


class UserModel(BaseModel):
    """User statistics, capacity history, and behavioral parameters (§4, §6.3)."""
    user_id: str
    timezone: str = "Asia/Kolkata"
    languages: list[str] = Field(default_factory=lambda: ["en"])
    reply_language_pref: Optional[str] = None
    active_hours: tuple[int, int] = (8, 22)
    quiet_hours: tuple[int, int] = (22, 7)
    nudge_intensity: Literal["gentle", "firm", "blunt"] = "firm"
    capacity_min_p50: int = 75  # Default ~2 focus blocks (TUNABLE §6.3)
    planning_multipliers: dict[str, float] = Field(default_factory=lambda: {
        "study": 1.5,
        "work": 1.5,
        "health": 1.2,
        "social": 1.2,
        "admin": 1.3,
        "creative": 1.6,
        "other": 1.5
    })
    completion_rates: dict[str, float] = Field(default_factory=dict)
    blocker_counts: dict[str, int] = Field(default_factory=dict)
    consecutive_misses: dict[str, int] = Field(default_factory=dict)
    nudge_stats: dict[str, Any] = Field(default_factory=dict)
    goals: list[Goal] = Field(default_factory=list)
    suspend_nudges_until: Optional[str] = None
    is_in_crisis: bool = False
    created_at: str = Field(default_factory=lambda: datetime.now().isoformat())
