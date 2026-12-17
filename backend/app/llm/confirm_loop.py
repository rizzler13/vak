"""
vāk — Confirmation Loop & Read-Back Engine (§3, §6.2, §15)

Rules:
1. No questionnaires. Infer from conversation, then confirm lightly.
2. Confirm before committing: The agent reads back what it heard ("I heard 3 things: …, right?")
   before anything becomes a commitment. A false commitment costs more trust than a missed one.
3. Voice edits: "cancel that", "make it 8pm", "skip the second one" must work in-session.
4. Multilingual: Supports English, Hindi, and Kannada affirmations and corrections.
"""

import re
import json
import logging
from typing import Optional, Literal
from pydantic import BaseModel, Field
from datetime import datetime

from app.models.extraction import ExtractedItem
from app.llm.temporal import resolve_due_date, extract_clock_time

logger = logging.getLogger("vak.confirm_loop")

# Multilingual affirmative tokens
AFFIRMATIVE_TOKENS = {
    "yes", "yeah", "yep", "sure", "sounds good", "correct", "right", "perfect", "done", "ok", "okay",
    "haan", "ha", "theek hai", "sahi hai", "bilkul", "chalega", "हाँ", "ठीक है", "सही है",
    "houdu", "sari", "kannada", "agabahudu", "aythu", "haudu", "ಹೌದು", "ಸರಿ", "ಆಯಿತು"
}

# Negative / cancellation tokens
REJECTION_TOKENS = {
    "no", "nope", "cancel", "none", "wrong", "not that", "stop", "never mind",
    "nahi", "galat", "mat karo", "रद्द", "नहीं",
    "beda", "illa", "tappu", "ಬೇಡ", "ಇಲ್ಲ", "ತಪ್ಪು"
}


class ConfirmDecision(BaseModel):
    """Result of processing a confirmation turn."""
    status: Literal["confirmed", "edited", "rejected", "clarifying"]
    items: list[ExtractedItem]
    agent_message: str
    minimum_win_index: Optional[int] = None


def format_readback(items: list[ExtractedItem], lang_hint: str = "en") -> str:
    """
    Formats extracted draft commitments into a spoken/readable readback:
    "I heard 3 things: 1. [A], 2. [B], 3. [C]. Right?"
    """
    commitments = [it for it in items if it.type in ("commitment", "intention")]

    if not commitments:
        return "I didn't catch any commitments yet. What's the main thing you want to get done today?"

    count = len(commitments)
    item_lines = []
    for i, it in enumerate(commitments, 1):
        time_str = f" at {it.due.raw}" if it.due and it.due.raw else ""
        item_lines.append(f"{i}. {it.text_en}{time_str}")

    items_text = ", ".join(item_lines) if count <= 2 else "; ".join(item_lines)

    if lang_hint == "hi":
        return f"Maine {count} baatein suni: {items_text}. Kya yeh sahi hai?"
    elif lang_hint == "kn":
        return f"Naanu {count} vishayagalanu kelisikonde: {items_text}. Sariyaagidheya?"
    else:
        noun = "thing" if count == 1 else "things"
        return f"I heard {count} {noun}: {items_text}. Right?"


async def process_confirmation_turn(
    user_reply: str,
    pending_items: list[ExtractedItem],
    reference_now: Optional[datetime] = None,
    llm_router = None,
) -> ConfirmDecision:
    """
    Evaluates user reply to the read-back.
    Handles affirmation, partial edit / time shift, or rejection.
    """
    if reference_now is None:
        reference_now = datetime.now()

    cleaned = user_reply.strip().lower()

    # 1. Direct affirmation
    if any(re.search(rf"\b{re.escape(token)}\b", cleaned) for token in AFFIRMATIVE_TOKENS):
        # User confirmed all pending items
        return ConfirmDecision(
            status="confirmed",
            items=pending_items,
            agent_message="Locked in. Which of these is your minimum win for today?"
        )

    # 2. Complete rejection
    if any(re.search(rf"\b{re.escape(token)}\b", cleaned) for token in REJECTION_TOKENS) and not any(w in cleaned for w in ["make it", "change", "cancel the", "only"]):
        return ConfirmDecision(
            status="rejected",
            items=[],
            agent_message="Scrapped those. What's the single task that actually matters today?"
        )

    # 3. Voice Edit or Partial Update (e.g. "cancel the second one", "make gym 8pm", "only the first one")
    # Check if user mentioned a clock time change:
    clock_time = extract_clock_time(cleaned)
    if clock_time and pending_items:
        # User is shifting time for a task
        hr, mn = clock_time
        time_str = f"{hr}:{mn:02d}"
        updated_items = []
        for it in pending_items:
            # Check if this item is referenced or if only 1 item
            if len(pending_items) == 1 or any(w in cleaned for w in it.text_en.lower().split()):
                new_due_raw = f"{hr}:{mn:02d}"
                iso_str, is_amb = resolve_due_date(new_due_raw, cleaned, reference_now)
                it.due.raw = new_due_raw
                it.due.resolved_iso = iso_str
                it.due.ambiguous = is_amb
            updated_items.append(it)

        return ConfirmDecision(
            status="edited",
            items=updated_items,
            agent_message=f"Updated time to {time_str}. Locked in. Ready to plan the day?"
        )

    # 4. Item dropping (e.g. "skip the second one", "cancel math")
    if any(w in cleaned for w in ["cancel", "skip", "remove", "drop", "beda", "hatao"]):
        remaining_items = []
        for i, it in enumerate(pending_items, 1):
            # Check ordinal reference like "second", "2", or keyword
            if f"#{i}" in cleaned or f"number {i}" in cleaned or (i == 2 and "second" in cleaned) or (i == 1 and "first" in cleaned):
                continue
            if any(w in cleaned for w in it.text_en.lower().split()):
                continue
            remaining_items.append(it)

        return ConfirmDecision(
            status="edited",
            items=remaining_items,
            agent_message=format_readback(remaining_items)
        )

    # Default fallback: Treat as refinement or ask
    return ConfirmDecision(
        status="clarifying",
        items=pending_items,
        agent_message="Got that. Should we lock in this plan or adjust anything?"
    )
