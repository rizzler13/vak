"""
vāk — Commitment Extraction Engine (§6.2)

Build Note Rules:
1. LLM does language and judgment. Code does time math, scheduling, counting and state changes.
2. Every LLM output is JSON validated against a schema. On failure: retry once, then fall back to asking the user one plain question.
3. Only `commitment` ("I'll", "I'm going to", "I will do X by …") and confirmed `intention` ("I should", "I need to") can become commitments.
4. Do not extract: past actions, hypotheticals ("if I had time"), other people's tasks, sarcasm, negations ("I won't go"), conditionals without a trigger.
5. Constraints ("class at 10", "dinner with family at 8") go to the day's fixed events, not tasks.
6. Ask at most one clarifying question, for the field that most changes the plan (usually when or first step).
7. If nothing is extractable, reply with a reflective line, not a made-up task.
8. Multilingual: EN / HI / KN and code-mixed within a sentence.
"""

import json
import logging
import re
from datetime import datetime
from typing import Optional

from app.models.extraction import ExtractionResponse, ExtractedItem, DueInfo
from app.llm.temporal import resolve_due_date
from app.config import settings

logger = logging.getLogger("vak.extraction")

EXTRACTION_SYSTEM_PROMPT = """You are the commitment extraction core for vāk, a voice-first commitment agent.
Your job is to analyze transcripts of spoken or written thoughts in English, Hindi (Latin or Devanagari), Kannada (Latin or Kannada script), or code-mixed speech, and extract discrete items into strict JSON.

### ITEM TYPES
- commitment: A firm, unambiguous promise the USER makes to do something in the future ("I will finish the slides by 4pm", "Kal subah 9 baje main presentation deliver karunga", "Naale belagge 7 gantege gym ge hogtini", "I'm going to deploy at 3:30pm").
- intention: A softer goal, need, or intention before full confirmation ("I need to call mom tonight", "I should study math", "Kal milte hain baat karte hain").
- wish: A vague aspiration without specific timeline, commitment, or first step ("I wish I could learn Japanese", "Maybe I should start learning Rust").
- past_done: An action already completed in the past ("I already submitted the report", "Kal maine report submit kar diya tha", "Maine subah exercise complete kar li thi").
- hypothetical: Conditional, speculative, or dependent on external triggers ("If the rain stops I might clean the garage", "If my advisor approves I will submit").
- other_person: A task belonging to or assigned to someone else ("Rohan will finish the designs", "Ananya is booking the venue").
- blocker: An external obstacle or problem preventing action ("Internet is down", "Laptop charger broken").
- constraint: A fixed external calendar appointment or immovable schedule block ("Dentist at 2pm", "Team sync at 11am", "Doctor appointment ide").
- energy_signal: A statement about mental/physical fatigue, energy level, or burnout ("I feel exhausted", "Head hurts", "Completely drained").

### CRITICAL RULES
1. SARCASM & IRONY: Sarcastic rejections ("Yeah right, like I'm totally going to wake up at 4 AM and run 15km") are NOT commitments. Mark as hypothetical or discard.
2. NEGATIONS: Statements of non-action ("I won't attend the alumni party tonight", "I will definitely not touch my phone", "kal gym nahi jaunga") are NOT actionable calendar commitments. Discard or omit them.
3. VOICE EDITS: If the user corrects or edits themselves in-session ("I will work on CP at 5pm. Actually cancel that, make it 7pm instead"), output ONLY the final updated item with the corrected time ("7pm") and discard the cancelled item.
4. HINDI 'KAL': Disambiguate past vs future based on surrounding verb markers.
   - Future: 'karunga', 'jaunga', 'shuru', 'bhejunga', 'dunga' -> due: {"raw": "kal ...", "ambiguous": false}
   - Past: 'diya tha', 'kiya tha', 'tha', 'thi', 'gaya tha' -> type: "past_done"
   - Ambiguous (no tense marker): due: {"raw": "kal", "ambiguous": true}
5. KANNADA FUTURE MARKERS: 'hogtini', 'maadthini', 'madona', 'mugisbeku', 'ಮಾಡುತ್ತೇನೆ' denote future commitment/obligation.
6. NO MADE-UP TASKS: If the user says nothing extractable, return `items: []` and an empathetic reflective line in `next_question`.
7. ONE QUESTION MAXIMUM: Ask AT MOST ONE clarifying question (`next_question`) for the single highest-value missing detail (usually 'when' or 'first step').

### OUTPUT JSON SCHEMA
Respond ONLY with a valid JSON object matching this exact schema:
{
  "items": [
    {
      "type": "commitment|intention|wish|past_done|hypothetical|other_person|blocker|constraint|energy_signal",
      "quote": "verbatim words spoken by user",
      "text_en": "normalized English summary of the item",
      "owner": "user|other",
      "due": {
        "raw": "raw extracted time phrase (e.g. 'kal subah 9 baje', '4pm today') or null",
        "resolved_iso": null,
        "ambiguous": false
      },
      "effort_min_est": null,
      "category": "study|work|health|social|admin|creative|other",
      "goal_hint": "short phrase or null",
      "confidence": 0.95,
      "missing_fields": ["when", "first_step"]
    }
  ],
  "next_question": "single highest-value question or null"
}
Do NOT include markdown formatting or backticks around the JSON.
"""


def _clean_json_str(content: str) -> str:
    """Strip markdown code fence blocks if returned by the LLM."""
    content = content.strip()
    if content.startswith("```"):
        lines = content.splitlines()
        if lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].startswith("```"):
            lines = lines[:-1]
        content = "\n".join(lines).strip()
    return content


async def extract_commitments_from_text(
    session_text: str,
    reference_now: Optional[datetime] = None,
    llm_router = None,
) -> ExtractionResponse:
    """
    Extract typed items from speech/text with schema validation and deterministic date-time resolution.
    Retries once on JSON validation failure; falls back to a plain question if retry fails.
    """
    if reference_now is None:
        reference_now = datetime.now()

    if not session_text or not session_text.strip():
        return ExtractionResponse(items=[], next_question="What's on your plate today?")

    # Import router if not passed
    if llm_router is None:
        from app.llm.llm_router import LLMRouter
        llm_router = LLMRouter()

    messages = [
        {"role": "system", "content": EXTRACTION_SYSTEM_PROMPT},
        {"role": "user", "content": f"Reference time: {reference_now.isoformat()}\nTranscript: {session_text}"},
    ]

    extraction_res: Optional[ExtractionResponse] = None

    # Attempt 1
    try:
        raw_output = await _call_llm(llm_router, messages)
        cleaned = _clean_json_str(raw_output)
        data = json.loads(cleaned)
        extraction_res = ExtractionResponse.model_validate(data)
    except Exception as e:
        logger.warning(f"Extraction attempt 1 failed validation ({e}). Retrying once...")
        # Retry once with error correction prompt
        retry_messages = messages + [
            {"role": "assistant", "content": raw_output if 'raw_output' in locals() else "{}"},
            {"role": "user", "content": f"Your response did not match the JSON schema. Error: {e}. Output ONLY valid JSON matching the schema."}
        ]
        try:
            retry_raw = await _call_llm(llm_router, retry_messages)
            cleaned_retry = _clean_json_str(retry_raw)
            data_retry = json.loads(cleaned_retry)
            extraction_res = ExtractionResponse.model_validate(data_retry)
        except Exception as retry_err:
            logger.error(f"Extraction attempt 2 failed ({retry_err}). Falling back to plain question.")
            return ExtractionResponse(
                items=[],
                next_question="I heard what you said, but didn't catch the exact tasks. What is the main thing you want to get done today?"
            )

    # Post-process with deterministic code:
    # 1. Resolve due dates deterministically with reference_now
    # 2. Prevent LLM from inventing or miscalculating clock math
    for item in extraction_res.items:
        if item.due and item.due.raw:
            iso_str, is_ambiguous = resolve_due_date(
                raw_expression=item.due.raw,
                sentence_context=item.quote or session_text,
                reference_now=reference_now,
            )
            item.due.resolved_iso = iso_str
            # Keep ambiguity flag if code detected it or LLM detected it
            item.due.ambiguous = item.due.ambiguous or is_ambiguous

    return extraction_res


async def _call_llm(llm_router, messages: list[dict]) -> str:
    """Helper to call LLMRouter non-streaming completion."""
    from groq import AsyncGroq
    from app.config import settings
    import httpx

    # 1. Groq (Fastest & Working)
    if settings.groq_api_key:
        client = None
        try:
            client = AsyncGroq(api_key=settings.groq_api_key)
            resp = await client.chat.completions.create(
                model=settings.groq_model,
                messages=messages,
                temperature=0.1,
                max_tokens=1024,
            )
            return resp.choices[0].message.content.strip()
        except Exception as e:
            logger.warning(f"Groq extraction call failed: {e}. Checking fallback...")
        finally:
            if client:
                try:
                    await client.close()
                except Exception:
                    pass

    # 2. OpenRouter fallback
    if settings.openrouter_api_key:
        try:
            headers = {
                "Authorization": f"Bearer {settings.openrouter_api_key}",
                "Content-Type": "application/json",
            }
            body = {
                "model": settings.openrouter_model,
                "messages": messages,
                "temperature": 0.1,
                "max_tokens": 1024,
            }
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.post("https://openrouter.ai/api/v1/chat/completions", headers=headers, json=body)
                if resp.status_code == 200:
                    return resp.json()["choices"][0]["message"]["content"].strip()
        except Exception as e:
            logger.warning(f"OpenRouter extraction call failed: {e}")

    # 3. Cerebras fallback
    if settings.cerebras_api_key:
        try:
            headers = {
                "Authorization": f"Bearer {settings.cerebras_api_key}",
                "Content-Type": "application/json",
            }
            body = {
                "model": settings.cerebras_model,
                "messages": messages,
                "temperature": 0.1,
                "max_tokens": 1024,
            }
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.post("https://api.cerebras.ai/v1/chat/completions", headers=headers, json=body)
                if resp.status_code == 200:
                    return resp.json()["choices"][0]["message"]["content"].strip()
        except Exception as e:
            logger.warning(f"Cerebras extraction call failed: {e}")

    raise RuntimeError("No working LLM provider available for extraction.")
