"""
vāk — Telegram Bot Channel Provider (§4, §7)

Implements MessageChannel for Telegram:
- Inbound voice notes and text messages
- Outbound nudges with inline action buttons (Done / 15m / Missed)
- Outbound voice notes
- Idempotent delivery & deduplication
"""

import json
import logging
from typing import Optional
import httpx

from app.config import settings
from app.providers.interfaces import MessageChannel, NudgeMessage

logger = logging.getLogger("vak.telegram")


class TelegramChannel(MessageChannel):
    """Telegram Bot message channel implementing MessageChannel interface."""

    def __init__(self, bot_token: Optional[str] = None):
        self.bot_token = bot_token or settings.telegram_bot_token
        self.base_url = f"https://api.telegram.org/bot{self.bot_token}" if self.bot_token else ""
        self._sent_nudge_ids: set[str] = set()  # Deduplication cache

    async def send_nudge(self, message: NudgeMessage) -> bool:
        """
        Sends an outbound nudge with inline keyboard action buttons (§6.6):
        [✅ Done] [⏱ 15m More] [❌ Missed]
        """
        # Idempotency check: don't double-send the same nudge
        nudge_key = f"{message.commitment_id}_{message.text}"
        if nudge_key in self._sent_nudge_ids:
            logger.info(f"Telegram nudge '{nudge_key}' already dispatched. Skipping duplicate.")
            return True

        if not self.bot_token:
            logger.info(f"[Mock Telegram Nudge] -> User {message.user_id}: '{message.text}' (Actions: {message.actions})")
            self._sent_nudge_ids.add(nudge_key)
            return True

        # Construct inline keyboard
        keyboard = {
            "inline_keyboard": [
                [
                    {"text": "✅ Done", "callback_data": f"done:{message.commitment_id}"},
                    {"text": "⏱ 15m More", "callback_data": f"extend:{message.commitment_id}"},
                    {"text": "❌ Missed", "callback_data": f"missed:{message.commitment_id}"}
                ]
            ]
        }

        body = {
            "chat_id": message.user_id,
            "text": message.text,
            "reply_markup": keyboard
        }

        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                res = await client.post(f"{self.base_url}/sendMessage", json=body)
                if res.status_code == 200:
                    self._sent_nudge_ids.add(nudge_key)
                    return True
                else:
                    logger.warning(f"Telegram API error {res.status_code}: {res.text}")
                    return False
        except Exception as e:
            logger.error(f"Failed to send Telegram nudge: {e}")
            return False

    async def send_voice_note(self, user_id: str, audio_bytes: bytes, caption: Optional[str] = None) -> bool:
        """Sends an audio voice note to the user via sendVoice."""
        if not self.bot_token:
            logger.info(f"[Mock Telegram Voice Note] -> User {user_id}: {len(audio_bytes)} bytes audio")
            return True

        files = {"voice": ("note.ogg", audio_bytes, "audio/ogg")}
        data = {"chat_id": user_id}
        if caption:
            data["caption"] = caption

        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                res = await client.post(f"{self.base_url}/sendVoice", data=data, files=files)
                return res.status_code == 200
        except Exception as e:
            logger.error(f"Failed to send Telegram voice note: {e}")
            return False

    async def download_file_bytes(self, file_id: str) -> Optional[bytes]:
        """Downloads voice audio bytes from Telegram API."""
        if not self.bot_token:
            return None

        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                res = await client.get(f"{self.base_url}/getFile?file_id={file_id}")
                if res.status_code == 200:
                    file_path = res.json()["result"]["file_path"]
                    file_url = f"https://api.telegram.org/file/bot{self.bot_token}/{file_path}"
                    res_file = await client.get(file_url)
                    if res_file.status_code == 200:
                        return res_file.content
        except Exception as e:
            logger.error(f"Failed to download Telegram voice file: {e}")
            return None
        return None
