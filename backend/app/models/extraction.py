"""
vāk — Commitment & Extraction Schemas (§6.2)

Pydantic schemas for LLM commitment extraction, validation, and serialization.
"""

from typing import Literal, Optional
from pydantic import BaseModel, Field


ItemType = Literal[
    "commitment",
    "intention",
    "wish",
    "past_done",
    "hypothetical",
    "other_person",
    "blocker",
    "constraint",
    "energy_signal",
]

OwnerType = Literal["user", "other"]

CategoryType = Literal[
    "study",
    "work",
    "health",
    "social",
    "admin",
    "creative",
    "other",
]


class DueInfo(BaseModel):
    """Due date and time expression extracted from transcript."""
    raw: Optional[str] = None
    resolved_iso: Optional[str] = None
    ambiguous: bool = False


class ExtractedItem(BaseModel):
    """An individual extracted item from the user's speech/text."""
    type: ItemType
    quote: str
    text_en: str
    owner: OwnerType = "user"
    due: DueInfo = Field(default_factory=DueInfo)
    effort_min_est: Optional[int] = None
    category: CategoryType = "other"
    goal_hint: Optional[str] = None
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    missing_fields: list[str] = Field(default_factory=list)


class ExtractionResponse(BaseModel):
    """Complete extraction payload returned by LLM reasoning pipeline."""
    items: list[ExtractedItem] = Field(default_factory=list)
    next_question: Optional[str] = None
