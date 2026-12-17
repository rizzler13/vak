"""
vāk — Voice Pipeline

The heart of Sprint 1.
Audio in → STT → LLM (streaming) → TTS (sentence-by-sentence) → Audio out.

Each sentence is synthesized as soon as it's complete from the LLM,
giving us audio output while the model is still generating.
"""

import time
import logging
import asyncio
from collections.abc import AsyncGenerator
from dataclasses import dataclass, field

from app.llm.llm_router import LLMRouter
from app.llm.prompts import build_messages, get_opening_prompt
from app.llm.agent_tools import AgentActionExtractor
from app.voice.stt import STTEngine
from app.voice.tts import TTSEngine
from app.storage.history_store import HistoryStore

logger = logging.getLogger("vak.pipeline")


def _bg_task_done(task: asyncio.Task):
    """Callback to log exceptions from fire-and-forget background tasks."""
    if task.cancelled():
        return
    exc = task.exception()
    if exc:
        logger.error(f"Background task failed: {exc}", exc_info=exc)


@dataclass
class PipelineMetrics:
    """Timing metrics for a single pipeline run."""

    stt_ms: float = 0.0
    llm_first_token_ms: float = 0.0
    tts_first_chunk_ms: float = 0.0
    total_first_audio_ms: float = 0.0
    sentences_generated: int = 0

    def log(self):
        logger.info(
            f"Pipeline metrics — "
            f"STT: {self.stt_ms:.0f}ms | "
            f"LLM→first token: {self.llm_first_token_ms:.0f}ms | "
            f"TTS→first chunk: {self.tts_first_chunk_ms:.0f}ms | "
            f"Total→first audio: {self.total_first_audio_ms:.0f}ms | "
            f"Sentences: {self.sentences_generated}"
        )


@dataclass
class SessionState:
    """Holds conversation state for a single session."""

    history: list[dict] = field(default_factory=list)
    is_new_session: bool = True
    insights: dict = field(default_factory=dict)
    action_plan: dict | None = None
    title: str = ""
    title_generated: bool = False

    def add_exchange(self, user_text: str, assistant_text: str):
        """Add a user/assistant exchange to history."""
        self.history.append({"role": "user", "content": user_text})
        self.history.append({"role": "assistant", "content": assistant_text})
        self.is_new_session = False

    def get_recent_history(self, max_turns: int = 10) -> list[dict]:
        """Get recent history, keeping it bounded."""
        # Each turn = 2 messages (user + assistant)
        max_messages = max_turns * 2
        return self.history[-max_messages:]


ACTIONABLE_KEYWORDS = (
    "api", "endpoint", "architecture", "flow", "diagram", "docker", "dockerfile",
    "db", "database", "schema", "table", "sql", "function", "code", "command",
    "cli", "terminal", "bug", "error", "exception", "fix", "test", "deploy",
    "deployment", "task", "todo", "pipeline", "build", "config", "yaml", "yml",
    "json", "git", "commit", "branch", "pr", "pull request", "refactor", "setup",
    "install", "implement", "script", "frontend", "backend", "auth", "server",
    "fastapi", "react", "html", "css", "websocket", "aws", "s3", "cloudfront",
    "step", "steps", "plan", "how to", "create", "generate", "write", "check", "run",
    "schedule", "routine", "morning", "dsa", "sadhana", "meditate", "workout", "gym",
    "study", "calendar", "timeline", "target", "solve", "breakdown", "timeblock", "protocol"
)


def _is_actionable_exchange(user_text: str, assistant_text: str) -> bool:
    """Frugal check: determine if exchange contains technical/actionable content."""
    combined = (user_text + " " + assistant_text).lower()
    if "`" in combined or "{" in combined or "$" in combined:
        return True
    return any(kw in combined for kw in ACTIONABLE_KEYWORDS)


class VoicePipeline:
    """
    Orchestrates the full voice loop:
    audio bytes → text → LLM response → audio bytes

    Streams audio chunks back as soon as each sentence is ready.
    """

    def __init__(
        self,
        stt_engine: STTEngine,
        tts_engine: TTSEngine,
        llm_client: LLMRouter,
    ):
        self._stt = stt_engine
        self._tts = tts_engine
        self._llm = llm_client
        self._agent = AgentActionExtractor(llm_router=self._llm)
        self._sessions: dict[str, SessionState] = {}
        self._storage = HistoryStore()

    async def get_or_load_session(self, session_id: str, user_id: str | None = None) -> SessionState:
        """Get the session from memory, or load it from storage if not in memory."""
        if session_id not in self._sessions:
            effective_user = user_id or "default"
            history = await self._storage.load_history(session_id, user_id=effective_user)
            insights = await self._storage.load_insights(effective_user)
            
            # Find the title from the listed sessions
            title = ""
            try:
                sessions = await self._storage.list_sessions(user_id=effective_user)
                for s in sessions:
                    if s["session_id"] == session_id:
                        title = s.get("title", "")
                        break
            except Exception:
                pass
            
            is_new = len(history) == 0
            self._sessions[session_id] = SessionState(
                history=history, 
                is_new_session=is_new,
                insights=insights,
                title=title or (f"Shift {session_id[:6].upper()}" if not is_new else "Seeking Clarity")
            )
        return self._sessions[session_id]

    async def get_opening(self, session_id: str) -> bytes:
        """
        Generate the opening ritual audio.
        vāk speaks first. Always.
        """
        session = await self.get_or_load_session(session_id)
        if not session.is_new_session:
            return b""

        opening_text = get_opening_prompt()
        logger.info(f"Opening ritual: '{opening_text}'")

        audio = await self._tts.synthesize(opening_text)

        # Store in history so the LLM knows what vāk said
        session.history.append({"role": "assistant", "content": opening_text})
        task = asyncio.create_task(self._storage.save_history(session_id, session.history, session.title))
        task.add_done_callback(_bg_task_done)

        return audio

    async def _update_insights_background(
        self, user_id: str, history: list[dict], session: SessionState, on_meta=None
    ):
        """Asynchronously analyze conversation, generate new insights, and save them."""
        try:
            new_insights = await self._llm.generate_insights(history, session.insights)
            if new_insights:
                session.insights = new_insights
                await self._storage.save_insights(user_id, new_insights)
                if on_meta:
                    await on_meta({"type": "insights", "data": new_insights})
        except Exception as e:
            logger.error(f"Failed to update insights in background: {e}", exc_info=True)

    async def _update_action_plan_background(
        self,
        user_text: str,
        assistant_text: str,
        history: list[dict],
        session: SessionState,
        on_meta=None,
        user_id: str = "default",
        session_id: str = "default",
    ):
        """Asynchronously analyze conversation, generate actionable plan/tasks, and stream to client."""
        # Frugality gate: skip LLM extraction if exchange is purely conversational
        if not _is_actionable_exchange(user_text, assistant_text):
            logger.debug("Skipping action plan extraction: exchange is purely conversational.")
            return

        try:
            plan = await self._agent.extract_action_plan(user_text, assistant_text, history)
            if plan:
                session.action_plan = plan
                if on_meta:
                    await on_meta({"type": "action_plan", "data": plan})

                # Automatically persist planned schedule blocks into CommitmentStore
                if user_id:
                    self._sync_plan_to_commitments(user_id, plan, session_id, session=session, user_text=user_text)
        except Exception as e:
            logger.error(f"Failed to update action plan in background: {e}", exc_info=True)

    def _sync_plan_to_commitments(
        self, user_id: str, plan: dict, session_id: str, session: SessionState | None = None, user_text: str = ""
    ):
        """Sync tasks from an extracted action plan into the user's active commitment store, calendar, and Notion."""
        try:
            import re
            from datetime import datetime, date, timedelta, time as dt_time
            from zoneinfo import ZoneInfo
            from app.config import settings
            from app.llm.temporal import resolve_due_date
            from app.storage.commitment_store import get_commitment_store
            from app.models.commitment import Commitment

            store = get_commitment_store()
            tasks = plan.get("tasks", [])
            if not tasks:
                return

            existing = store.get_active_commitments(user_id)
            existing_texts = {c.text_en.lower().strip() for c in existing}

            # Day comes from what the user said ("tomorrow", "naale", "kal"), in their timezone
            tz = ZoneInfo(settings.user_timezone)
            now = datetime.now(tz)
            day_iso, _ = resolve_due_date(user_text, user_text, now)
            today = datetime.fromisoformat(day_iso).date() if day_iso else now.date()

            DISALLOWED_PREFIXES = (
                "instruct", "provide", "generate", "identify", "await", "acknowledge",
                "receive", "structure", "select", "wait for", "parse", "sync", "define",
                "ask user", "tell user", "confirm sync", "dsa block with"
            )

            for t in tasks:
                raw_text = t.get("text", "").strip()
                if not raw_text or raw_text.lower() in existing_texts:
                    continue

                # Ignore fragments or junk
                if len(raw_text) < 3 or raw_text in (").", ")", "]", "}"):
                    continue

                # Filter out assistant/bot meta instructions
                low_raw = raw_text.lower().strip()
                if any(low_raw.startswith(p) for p in DISALLOWED_PREFIXES):
                    continue

                # Parse time range like "06:30 - 07:00: Sadhana" or "1. 07:00 - 08:00: Running"
                time_match = re.search(r"(\d{1,2}):(\d{2})(?:\s*-\s*(\d{1,2}):(\d{2}))?\s*[:\-]?\s*(.*)", raw_text)

                due_at = None
                effort_min = 30
                clean_title = raw_text

                if time_match:
                    start_h, start_m, end_h, end_m, rest = time_match.groups()
                    if rest and rest.strip():
                        clean_title = rest.strip()

                    try:
                        sh, sm = int(start_h), int(start_m)
                        start_dt = datetime.combine(today, dt_time(sh, sm), tzinfo=tz)
                        if start_dt < now:
                            # A block that already passed today means the next occurrence
                            start_dt += timedelta(days=1)
                        due_at = start_dt.isoformat()

                        if end_h and end_m:
                            eh, em = int(end_h), int(end_m)
                            end_dt = datetime.combine(start_dt.date(), dt_time(eh, em), tzinfo=tz)
                            diff = (end_dt - start_dt).total_seconds() / 60
                            if diff > 0:
                                effort_min = int(diff)
                    except Exception:
                        pass

                # Infer category
                cat = "other"
                lower_title = clean_title.lower()
                if any(k in lower_title for k in ("dsa", "study", "read", "system design", "code", "paper")):
                    cat = "study"
                elif any(k in lower_title for k in ("run", "gym", "workout", "sadhana", "meditate", "bath", "walk")):
                    cat = "health"
                elif any(k in lower_title for k in ("api", "deploy", "docker", "fix", "bug", "feature", "pr")):
                    cat = "work"

                comm = Commitment(
                    user_id=user_id,
                    text_en=clean_title,
                    quote_original=raw_text,
                    state="SCHEDULED" if due_at else "CONFIRMED",
                    due_at=due_at,
                    effort_est_min=effort_min,
                    source_session_id=session_id,
                    category=cat,
                )
                store.create_commitment(comm)
                existing_texts.add(clean_title.lower())
                logger.info(f"Auto-synced planned commitment to ledger: '{clean_title}' ({effort_min} min, due: {due_at})")

            # Background Google Calendar sync
            try:
                from app.providers.calendar import GoogleCalendarProvider, CalendarEvent
                cal_provider = GoogleCalendarProvider()
                for c in store.get_active_commitments(user_id):
                    if c.due_at and c.source_session_id == session_id:
                        s_dt = datetime.fromisoformat(c.due_at)
                        e_dt = s_dt + timedelta(minutes=c.effort_est_min or 30)
                        ev = CalendarEvent(
                            id=c.id,
                            title=c.text_en,
                            start_time=s_dt,
                            end_time=e_dt,
                            description=f"{c.quote_original or c.text_en} | Category: {c.category}",
                        )
                        task_c = asyncio.create_task(cal_provider.create_event(user_id, ev))
                        task_c.add_done_callback(_bg_task_done)
            except Exception as ce:
                logger.warning(f"Calendar background sync error: {ce}")

            # Background Notion note sync
            try:
                from app.providers.notion import NotionProvider
                notion = NotionProvider()
                all_comms = [c.model_dump() for c in store.get_active_commitments(user_id)]
                h = session.history if session else []
                ins = session.insights if session else None
                tit = session.title if session else f"Vāk Strategy — {today.strftime('%b %d')}"
                task_n = asyncio.create_task(
                    notion.sync_session_notes(
                        session_id=session_id,
                        title=tit,
                        history=h,
                        commitments=all_comms,
                        insights=ins,
                        user_id=user_id,
                    )
                )
                task_n.add_done_callback(_bg_task_done)
            except Exception as ne:
                logger.warning(f"Notion background sync error: {ne}")

        except Exception as e:
            logger.error(f"Failed to sync plan tasks to commitments: {e}", exc_info=True)

    async def process(
        self, audio_bytes: bytes, session_id: str = "default", on_meta=None, user_id: str | None = None
    ) -> AsyncGenerator[bytes, None]:
        """
        Full pipeline: audio in → audio chunks out.

        Yields WAV audio bytes for each sentence as it's generated.
        """
        t_pipeline_start = time.perf_counter()
        metrics = PipelineMetrics()
        session = await self.get_or_load_session(session_id, user_id=user_id)

        # ── Step 1: STT with Context-Aware Language Hint ──
        t_stt_start = time.perf_counter()
        language_hint = None
        if session.history:
            recent_text = " ".join([m.get("content", "") for m in session.history[-3:]])
            if any("\u0C80" <= c <= "\u0CFF" for c in recent_text) or any(
                kw in recent_text.lower() for kw in ("kannada", "kannadadalli", "kannadaa", "kannadadall")
            ):
                language_hint = "kn"

        user_text = await self._stt.transcribe(audio_bytes, language=language_hint)
        metrics.stt_ms = (time.perf_counter() - t_stt_start) * 1000

        if not user_text.strip():
            logger.warning("STT returned empty text, skipping")
            return

        logger.info(f"User said: '{user_text}'")
        if on_meta:
            await on_meta({"type": "transcript", "role": "user", "text": user_text})

        # ── Step 2: Build messages with insights injected ──
        messages = build_messages(
            user_text=user_text,
            history=session.get_recent_history(),
            insights=session.insights,
        )

        # ── Step 3: Stream LLM → TTS sentence by sentence ──
        full_response = ""
        first_audio = True

        async for sentence in self._llm.stream_sentences(messages):
            if first_audio:
                metrics.llm_first_token_ms = (
                    time.perf_counter() - t_pipeline_start
                ) * 1000 - metrics.stt_ms

            # Synthesize this sentence
            t_tts = time.perf_counter()
            audio_chunk = await self._tts.synthesize(sentence)
            tts_ms = (time.perf_counter() - t_tts) * 1000

            if audio_chunk:
                if first_audio:
                    metrics.tts_first_chunk_ms = tts_ms
                    metrics.total_first_audio_ms = (
                        time.perf_counter() - t_pipeline_start
                    ) * 1000
                    first_audio = False

            full_response += sentence + " "
            metrics.sentences_generated += 1

            if on_meta:
                await on_meta({"type": "transcript", "role": "assistant", "text": sentence})

            if audio_chunk:
                yield audio_chunk

        # ── Step 4: Update session history and save ──
        session.add_exchange(user_text, full_response.strip())
        
        # Frugal title generation: only once per session after 2+ messages
        if len(session.history) >= 2 and not session.title_generated:
            if not session.title or session.title in ("Seeking Clarity", "") or session.title.startswith("Shift "):
                session.title_generated = True
                try:
                    title = await self._llm.generate_session_title(session.history)
                    session.title = title
                except Exception as e:
                    logger.error(f"Failed to generate session title: {e}")
                    session.title = f"Shift {session_id[:6].upper()}"
                
        task = asyncio.create_task(self._storage.save_history(session_id, session.history, session.title, user_id=user_id))
        # Action plan and commitment sync
        task_plan = asyncio.create_task(
            self._update_action_plan_background(
                user_text, full_response.strip(), session.history, session, on_meta=on_meta, user_id=user_id or "default", session_id=session_id
            )
        )
        task_plan.add_done_callback(_bg_task_done)

        # Frugal insights update: only run once every 6 turns to conserve TPM/RPM
        if len(session.history) >= 4 and len(session.history) % 6 == 0:
            task = asyncio.create_task(self._update_insights_background(user_id or "default", session.history, session, on_meta))
            task.add_done_callback(_bg_task_done)

        # ── Log metrics ──
        metrics.log()
        if on_meta:
            await on_meta({
                "type": "metrics",
                "stt_ms": metrics.stt_ms,
                "llm_ms": metrics.llm_first_token_ms,
                "tts_ms": metrics.tts_first_chunk_ms,
            })

    async def process_text(
        self, user_text: str, session_id: str = "default", on_meta=None, user_id: str | None = None
    ) -> AsyncGenerator[bytes, None]:
        """
        Text-only pipeline (skip STT).
        Useful for the web test client that does STT in the browser.
        """
        t_start = time.perf_counter()
        metrics = PipelineMetrics()
        session = await self.get_or_load_session(session_id, user_id=user_id)

        logger.info(f"User text: '{user_text}'")
        if on_meta:
            await on_meta({"type": "transcript", "role": "user", "text": user_text})

        messages = build_messages(
            user_text=user_text,
            history=session.get_recent_history(),
            insights=session.insights,
        )

        full_response = ""
        first_audio = True

        async for sentence in self._llm.stream_sentences(messages):
            if first_audio:
                metrics.llm_first_token_ms = (time.perf_counter() - t_start) * 1000

            t_tts = time.perf_counter()
            audio_chunk = await self._tts.synthesize(sentence)
            tts_ms = (time.perf_counter() - t_tts) * 1000

            if audio_chunk:
                if first_audio:
                    metrics.total_first_audio_ms = (
                        time.perf_counter() - t_start
                    ) * 1000
                    metrics.tts_first_chunk_ms = tts_ms
                    first_audio = False

            full_response += sentence + " "
            metrics.sentences_generated += 1

            if on_meta:
                await on_meta({"type": "transcript", "role": "assistant", "text": sentence})

            if audio_chunk:
                yield audio_chunk

        session.add_exchange(user_text, full_response.strip())
        
        # Frugal title generation: only once per session after 2+ messages
        if len(session.history) >= 2 and not session.title_generated:
            if not session.title or session.title in ("Seeking Clarity", "") or session.title.startswith("Shift "):
                session.title_generated = True
                try:
                    title = await self._llm.generate_session_title(session.history)
                    session.title = title
                except Exception as e:
                    logger.error(f"Failed to generate session title: {e}")
                    session.title = f"Shift {session_id[:6].upper()}"
                
        task = asyncio.create_task(self._storage.save_history(session_id, session.history, session.title, user_id=user_id))
        # Action plan and commitment sync
        task_plan = asyncio.create_task(
            self._update_action_plan_background(
                user_text, full_response.strip(), session.history, session, on_meta=on_meta, user_id=user_id or "default", session_id=session_id
            )
        )
        task_plan.add_done_callback(_bg_task_done)

        # Frugal insights update: only run once every 6 turns to conserve TPM/RPM
        if len(session.history) >= 4 and len(session.history) % 6 == 0:
            task = asyncio.create_task(self._update_insights_background(user_id or "default", session.history, session, on_meta))
            task.add_done_callback(_bg_task_done)
        
        metrics.log()
        if on_meta:
            await on_meta({
                "type": "metrics",
                "stt_ms": 0.0,
                "llm_ms": metrics.llm_first_token_ms,
                "tts_ms": metrics.tts_first_chunk_ms,
            })
