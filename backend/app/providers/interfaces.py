"""
vāk — Provider Interfaces

Clean abstract interfaces for swapping components:
- STTProvider: Speech-to-Text
- LLMProvider: Language & Judgment
- TTSProvider: Text-to-Speech
- CalendarProvider: Calendar integration (Google, CalDAV, etc.)
- MessageChannel: Outbound messaging (Telegram, Web Push, etc.)
"""

from abc import ABC, abstractmethod
from typing import AsyncGenerator, Optional
from datetime import datetime
from pydantic import BaseModel


class TranscriptSegment(BaseModel):
    """Audio segment transcript with language identification."""
    text: str
    language: str = "en"  # "en", "hi", "kn", etc.
    start_ms: int = 0
    end_ms: int = 0
    pause_before_ms: int = 0
    confidence: float = 1.0


class STTProvider(ABC):
    """Interface for Speech-to-Text providers."""

    @abstractmethod
    async def transcribe(self, audio_bytes: bytes, language_hint: Optional[str] = None) -> str:
        """Transcribe raw audio bytes to text string."""
        ...

    @abstractmethod
    async def transcribe_segments(self, audio_bytes: bytes) -> list[TranscriptSegment]:
        """Transcribe audio into segmented transcripts with per-segment language detection."""
        ...


class LLMProvider(ABC):
    """Interface for LLM language and judgment providers."""

    @abstractmethod
    async def complete(self, messages: list[dict], temperature: float = 0.2, max_tokens: int = 1024) -> str:
        """Generate full completion text."""
        ...

    @abstractmethod
    async def stream_response(self, messages: list[dict], temperature: float = 0.7, max_tokens: int = 512) -> AsyncGenerator[str, None]:
        """Stream completion tokens."""
        ...


class TTSProvider(ABC):
    """Interface for Text-to-Speech providers."""

    @abstractmethod
    async def synthesize(self, text: str, voice: Optional[str] = None, language: str = "en") -> bytes:
        """Synthesize text into audio WAV/MP3 bytes."""
        ...

    @abstractmethod
    async def stream_audio(self, text_stream: AsyncGenerator[str, None], voice: Optional[str] = None) -> AsyncGenerator[bytes, None]:
        """Stream synthesized audio chunks from a stream of text sentences."""
        ...


class CalendarEvent(BaseModel):
    """Calendar event representation."""
    id: Optional[str] = None
    title: str
    start_time: datetime
    end_time: datetime
    description: Optional[str] = None
    is_tentative: bool = True
    calendar_id: Optional[str] = None


class TimeSlot(BaseModel):
    """Free/busy time window."""
    start_time: datetime
    end_time: datetime


class CalendarProvider(ABC):
    """Interface for Calendar providers (Google Calendar, etc.)."""

    @abstractmethod
    async def get_free_busy(self, user_id: str, start: datetime, end: datetime) -> list[TimeSlot]:
        """Fetch busy time slots for user between start and end."""
        ...

    @abstractmethod
    async def create_event(self, user_id: str, event: CalendarEvent) -> CalendarEvent:
        """Create a block in user's Vāk calendar (never edits external non-Vāk events)."""
        ...

    @abstractmethod
    async def update_event(self, user_id: str, event_id: str, updates: dict) -> CalendarEvent:
        """Update an existing Vāk calendar event."""
        ...

    @abstractmethod
    async def delete_event(self, user_id: str, event_id: str) -> bool:
        """Delete an event from Vāk calendar."""
        ...


class NudgeMessage(BaseModel):
    """Outbound nudge message representation."""
    user_id: str
    text: str
    commitment_id: Optional[str] = None
    channel: str = "web_push"  # "telegram", "web_push", etc.
    urgency: str = "normal"  # "normal", "high"
    actions: list[str] = ["Done", "15m More", "Missed"]


class MessageChannel(ABC):
    """Interface for outbound push/message channels."""

    @abstractmethod
    async def send_nudge(self, message: NudgeMessage) -> bool:
        """Dispatch a nudge notification to the user."""
        ...

    @abstractmethod
    async def send_voice_note(self, user_id: str, audio_bytes: bytes, caption: Optional[str] = None) -> bool:
        """Send a voice note to the user."""
        ...
