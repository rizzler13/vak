"""
vāk — Close-Out Session & Miss Diagnosis Engine (§6.6, §6.7)

Evening 2-minute close-out session that:
1. Reviews today's commitments
2. Closes completed blocks -> DONE
3. Diagnoses missed blocks -> MISSED -> DIAGNOSED
4. Classifies free-speech reasons using LLM without multiple-choice questionnaires
5. Applies deterministic interventions based on miss labels (§6.7)
6. Enforces 'Never miss twice' rule (automatic shrinking and protection)
7. Triggers WOOP obstacle questions for repeat misses
"""

import json
import logging
from typing import Optional, Literal
from pydantic import BaseModel, Field
from datetime import datetime

from app.models.commitment import Commitment, MissReason, UserModel
from app.storage.commitment_store import CommitmentStore, get_commitment_store

logger = logging.getLogger("vak.closeout")

MISS_DIAGNOSIS_PROMPT = """You are the close-out diagnosis engine for vāk, a voice-first commitment agent.
The user did not complete their planned commitment today. They answered the open question: "What got in the way?"

Your job is to analyze their free-speech answer and classify the root cause into EXACTLY ONE of these 8 labels:
- too_big: The task felt overwhelming, too long, or too daunting to tackle all at once.
- overplanned: There were simply too many tasks today, day ran out of hours, or planning fallacy occurred.
- forgot: Simply slipped the user's mind, lacked an action trigger or reminder at the critical moment.
- unclear_next_step: Didn't know where to start, stalled on the first action step, or vague requirements.
- low_energy: Exhaustion, brain fog, fatigue, headache, or low physical/mental energy.
- avoidance: Procrastinated due to emotional resistance, fear of failure, dread, or unpleasantness.
- external_event: Real emergency, unexpected family obligation, urgent work fire drill, or unavoidable disruption.
- changed_mind: User explicitly decided the task is no longer valuable, relevant, or worth doing.

RULES:
1. Respond ONLY with valid JSON.
2. If confidence is below 0.7, formulate a single clarifying question.
3. Be objective. Don't lecture or guilt the user.

SCHEMA:
{
  "label": "too_big|overplanned|forgot|unclear_next_step|low_energy|avoidance|external_event|changed_mind",
  "confidence": 0.95,
  "explanation": "brief 1-sentence reason for classification",
  "clarifying_question": "question if confidence < 0.7, else null"
}
"""

# Deterministic interventions corresponding to each miss label (§6.7)
INTERVENTIONS = {
    "too_big": {
        "action": "shrink",
        "description": "Auto-split task and schedule only the first piece (≤20 min).",
        "suggested_duration_min": 15
    },
    "overplanned": {
        "action": "reduce_cap",
        "description": "Reduce tomorrow's capacity cap and trim lower-priority tasks.",
        "suggested_duration_min": None
    },
    "forgot": {
        "action": "add_anchor_nudge",
        "description": "Add a nudge at the block start and anchor to an existing daily routine.",
        "suggested_duration_min": None
    },
    "unclear_next_step": {
        "action": "force_first_step",
        "description": "Prompt for a 2-minute starting action before rescheduling.",
        "suggested_duration_min": None
    },
    "low_energy": {
        "action": "move_to_peak_window",
        "description": "Shift task to morning peak energy window, or switch to 10-minute fallback version.",
        "suggested_duration_min": 10
    },
    "avoidance": {
        "action": "reframe_or_drop",
        "description": "Examine what feels unpleasant; offer choice to reframe with tiny first step or drop.",
        "suggested_duration_min": 10
    },
    "external_event": {
        "action": "reschedule_clean",
        "description": "Reschedule to next available slot without penalty.",
        "suggested_duration_min": None
    },
    "changed_mind": {
        "action": "drop_or_park",
        "description": "Offer to drop or park the task cleanly without guilt.",
        "suggested_duration_min": None
    }
}


class DiagnosisResult(BaseModel):
    label: MissReason
    confidence: float
    explanation: str
    clarifying_question: Optional[str] = None
    intervention: dict
    woop_question: Optional[str] = None
    never_miss_twice_triggered: bool = False


async def diagnose_miss(
    commitment: Commitment,
    user_explanation: str,
    user_model: Optional[UserModel] = None,
    llm_router = None,
) -> DiagnosisResult:
    """
    Classifies the user's free-speech explanation for missing a commitment.
    Applies deterministic intervention, 'never miss twice' checks, and WOOP trigger.
    """
    # Safety & pushback exemption check (§11)
    from app.safety.crisis import is_exempt_from_pushback
    if is_exempt_from_pushback(commitment.category, commitment.text_en):
        return DiagnosisResult(
            label="low_energy",
            confidence=1.0,
            explanation="Health, rest, or emotional topic: pushback strictly exempt (§11).",
            clarifying_question=None,
            intervention={
                "action": "protect_rest",
                "description": "Protect rest and healing; zero pushback applied.",
                "suggested_duration_min": 0
            },
            woop_question=None,
            never_miss_twice_triggered=False
        )

    if not user_explanation or not user_explanation.strip():
        # Default to unclear or external if silence/no explanation
        return DiagnosisResult(
            label="external_event",
            confidence=0.5,
            explanation="No explanation provided.",
            clarifying_question="What got in the way today?",
            intervention=INTERVENTIONS["external_event"]
        )

    # Call LLM router for classification
    from app.llm.extraction import _call_llm, _clean_json_str

    if llm_router is None:
        from app.llm.llm_router import LLMRouter
        llm_router = LLMRouter()

    messages = [
        {"role": "system", "content": MISS_DIAGNOSIS_PROMPT},
        {"role": "user", "content": f"Task: '{commitment.text_en}'\nUser answer: '{user_explanation}'"}
    ]

    try:
        raw_output = await _call_llm(llm_router, messages)
        cleaned = _clean_json_str(raw_output)
        data = json.loads(cleaned)
        label = data.get("label", "external_event")
        if label not in INTERVENTIONS:
            label = "external_event"
        confidence = float(data.get("confidence", 0.8))
        explanation = data.get("explanation", "")
        clarifying_q = data.get("clarifying_question")
    except Exception as e:
        logger.warning(f"Diagnosis LLM call failed ({e}). Defaulting to external_event.")
        label = "external_event"
        confidence = 0.5
        explanation = "Automated fallback"
        clarifying_q = None

    # Deterministic Interventions
    intervention = INTERVENTIONS.get(label, INTERVENTIONS["external_event"])

    # Check "Never Miss Twice" rule (§6.6)
    # If this category had a miss yesterday, shrink automatically and protect
    cat = commitment.category or "other"
    prev_misses = (user_model.consecutive_misses.get(cat, 0)) if user_model else 0
    never_miss_twice = prev_misses >= 1

    woop_q = None
    # Check repeat misses on a goal or task: trigger WOOP obstacle question (§6.7)
    if commitment.defer_count >= 2 or prev_misses >= 2:
        woop_q = f"What is the most likely obstacle that could get in your way next time, and what specific action will you take when it happens?"

    return DiagnosisResult(
        label=label,
        confidence=confidence,
        explanation=explanation,
        clarifying_question=clarifying_q,
        intervention=intervention,
        woop_question=woop_q,
        never_miss_twice_triggered=never_miss_twice
    )


class CloseOutItemReview(BaseModel):
    commitment_id: str
    status: Literal["done", "missed", "extended_15m"]
    user_note: Optional[str] = None


class CloseOutSummary(BaseModel):
    total_reviewed: int
    completed_count: int
    missed_count: int
    diagnosed_items: list[dict]
    agent_closing_message: str


async def run_closeout_session(
    user_id: str,
    reviews: list[CloseOutItemReview],
    store: Optional[CommitmentStore] = None,
    llm_router = None,
) -> CloseOutSummary:
    """
    Executes the close-out session turn for today's commitments:
    - Moves completed items to DONE
    - Moves missed items to MISSED, then DIAGNOSED with intervention
    - Updates user model stats (completion rates and consecutive misses)
    - Returns closeout report
    """
    if store is None:
        store = get_commitment_store()

    user_model = store.get_user_model(user_id)
    diagnosed_items = []
    completed_count = 0
    missed_count = 0

    for rev in reviews:
        commitment = store.get_commitment(rev.commitment_id)
        if not commitment:
            continue

        if rev.status == "done":
            # Transition to DONE
            store.update_commitment_state(
                commitment_id=commitment.id,
                new_state="DONE",
                event_type="done",
                payload={"closed_at": datetime.now().isoformat()}
            )
            completed_count += 1
            # Reset consecutive misses for category
            cat = commitment.category or "other"
            user_model.consecutive_misses[cat] = 0

        elif rev.status == "missed":
            # 1. Transition to MISSED
            store.update_commitment_state(
                commitment_id=commitment.id,
                new_state="MISSED",
                event_type="missed",
                payload={"user_note": rev.user_note or ""}
            )
            missed_count += 1

            # 2. Diagnose
            diagnosis = await diagnose_miss(
                commitment=commitment,
                user_explanation=rev.user_note or "",
                user_model=user_model,
                llm_router=llm_router
            )

            # 3. Transition to DIAGNOSED
            commitment.miss_reason = diagnosis.label
            store.update_commitment_state(
                commitment_id=commitment.id,
                new_state="DIAGNOSED",
                event_type="diagnosed",
                payload={
                    "miss_reason": diagnosis.label,
                    "confidence": diagnosis.confidence,
                    "intervention": diagnosis.intervention,
                    "never_miss_twice": diagnosis.never_miss_twice_triggered,
                }
            )

            # Track consecutive misses
            cat = commitment.category or "other"
            user_model.consecutive_misses[cat] = user_model.consecutive_misses.get(cat, 0) + 1
            user_model.blocker_counts[diagnosis.label] = user_model.blocker_counts.get(diagnosis.label, 0) + 1

            diagnosed_items.append({
                "commitment_id": commitment.id,
                "text_en": commitment.text_en,
                "diagnosis": diagnosis.model_dump()
            })

    # Save updated user model stats
    store.save_user_model(user_model)

    # Format closing message
    total = completed_count + missed_count
    if total > 0 and completed_count == total:
        msg = f"Clean sweep today: {completed_count} of {total} done. Rest up."
    elif completed_count > 0:
        msg = f"{completed_count} of {total} locked in. We diagnosed the rest; tomorrow's plan will adjust."
    else:
        msg = "Rough day. No guilt — the misses are data. We'll size tomorrow down to your actual capacity."

    return CloseOutSummary(
        total_reviewed=total,
        completed_count=completed_count,
        missed_count=missed_count,
        diagnosed_items=diagnosed_items,
        agent_closing_message=msg
    )
