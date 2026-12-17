"""
vāk — LLM Task Sharpening Engine (§6.5 step 1)

Takes confirmed commitments, fixed constraints, and user context to generate:
1. first_step_2min: A concrete, physical starting action that takes <= 2 minutes.
2. if_then: Implementation intention ("If it is [time/anchor], then I [action]").
3. fallback_min_version: 10-minute stripped-down version if the day collapses.
"""

import json
import logging
from typing import Optional
from pydantic import BaseModel, Field

from app.models.commitment import Commitment
from app.llm.extraction import _call_llm, _clean_json_str

logger = logging.getLogger("vak.sharpen")

SHARPEN_SYSTEM_PROMPT = """You are the plan sharpening engine for vāk, a voice-first commitment agent.
For each confirmed task, your job is to produce 3 psychological implementation hooks backed by behavioral science:
1. first_step_2min: A concrete, friction-free physical starting action taking <= 2 minutes (e.g. "Open the project folder and create solution.py", "Put on running shoes and fill water bottle").
2. if_then: A Gollwitzer implementation intention ("If [trigger/time/place], then [action]").
3. fallback_min_version: A 10-minute micro-version that preserves momentum if the day completely falls apart.

RULES:
- Respond ONLY with valid JSON.
- Every task MUST receive all 3 hooks.
- Keep them ultra-specific, concrete, and brief.

SCHEMA:
{
  "tasks": [
    {
      "commitment_id": "string",
      "first_step_2min": "concrete <=2 min action",
      "if_then": "If ..., then I ...",
      "fallback_min_version": "10-minute emergency version"
    }
  ]
}
"""


class SharpenedTaskHook(BaseModel):
    commitment_id: str
    first_step_2min: str
    if_then: str
    fallback_min_version: str


class SharpenResponse(BaseModel):
    tasks: list[SharpenedTaskHook] = Field(default_factory=list)


async def sharpen_commitments(
    commitments: list[Commitment],
    constraints_summary: str = "",
    llm_router = None,
) -> dict[str, SharpenedTaskHook]:
    """
    Calls LLM to generate implementation intentions, 2-minute first steps,
    and 10-minute fallback versions for confirmed commitments.
    """
    if not commitments:
        return {}

    task_payload = [
        {"id": c.id, "title": c.text_en, "category": c.category, "due_at": c.due_at}
        for c in commitments
    ]

    messages = [
        {"role": "system", "content": SHARPEN_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": f"Confirmed Tasks:\n{json.dumps(task_payload, indent=2)}\nCalendar Constraints: {constraints_summary}"
        }
    ]

    if llm_router is None:
        from app.llm.llm_router import LLMRouter
        llm_router = LLMRouter()

    try:
        raw_output = await _call_llm(llm_router, messages)
        cleaned = _clean_json_str(raw_output)
        data = json.loads(cleaned)
        parsed = SharpenResponse.model_validate(data)
        return {t.commitment_id: t for t in parsed.tasks}
    except Exception as e:
        logger.warning(f"Sharpening LLM call failed ({e}). Generating heuristic fallbacks.")
        # Heuristic fallback if LLM unavailable
        hooks = {}
        for c in commitments:
            hooks[c.id] = SharpenedTaskHook(
                commitment_id=c.id,
                first_step_2min=f"Open workspace and write the first line of {c.text_en}",
                if_then=f"If scheduled block begins, then I immediately start {c.text_en}",
                fallback_min_version=f"10 minutes of initial focus on {c.text_en}"
            )
        return hooks
