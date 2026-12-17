"""
vāk — Text-to-Speech Engines

Engines:
1. KokoroTTS — local, offline, ~300MB model, runs on CPU. Free. Needs ~1GB RAM.
2. CartesiaTTS — streaming API, lower latency, costs money.
3. EdgeTTS — free cloud neural voices (EN/HI/KN). Default on small hosts.

Kokoro and Cartesia produce WAV, EdgeTTS produces MP3.
"""

import io
import os
import time
import logging
from abc import ABC, abstractmethod
from pathlib import Path

import numpy as np
import soundfile as sf

from app.config import settings

logger = logging.getLogger("vak.tts")

# Cache directory for model files
_CACHE_DIR = Path.home() / ".cache" / "vak"


def contains_kannada(text: str) -> bool:
    """Check if string contains Kannada Unicode characters (U+0C80 - U+0CFF)."""
    return any("\u0C80" <= char <= "\u0CFF" for char in text)


def contains_unsupported_script(text: str) -> bool:
    """
    Check if string contains non-Kannada South Indic scripts currently unsupported:
    Telugu (\u0C00-\u0C7F), Tamil (\u0B80-\u0BFF), Malayalam (\u0D00-\u0D7F).
    Passing these to English/Hindi acoustic models causes severe phonetic distortion or garbled noise.
    """
    return any(
        ("\u0C00" <= char <= "\u0C7F") or  # Telugu
        ("\u0B80" <= char <= "\u0BFF") or  # Tamil
        ("\u0D00" <= char <= "\u0D7F")     # Malayalam
        for char in text
    )


class TTSEngine(ABC):
    """Base class for TTS engines."""

    @abstractmethod
    async def synthesize(self, text: str) -> bytes:
        """Convert text to WAV/MP3 audio bytes. Returns empty bytes if unsupported script."""
        ...


class EdgeTTS(TTSEngine):
    """
    Microsoft Edge Neural TTS — free high-quality neural Indic speech.
    Supports native Kannada ('kn-IN-GaganNeural' / 'kn-IN-SapnaNeural') and Hindi.
    """

    def __init__(self, voice: str | None = None):
        # None = pick the voice from the script of each sentence
        self._voice = voice

    def _voice_for(self, text: str) -> str:
        if self._voice:
            return self._voice
        if contains_kannada(text):
            return settings.edge_voice_kn
        if any("\u0900" <= ch <= "\u097F" for ch in text):
            return settings.edge_voice_hi
        return settings.edge_voice_en

    async def synthesize(self, text: str) -> bytes:
        if not text or not text.strip():
            return b""

        voice = self._voice_for(text)
        t_start = time.perf_counter()
        try:
            import edge_tts

            communicate = edge_tts.Communicate(text, voice=voice)
            chunks = []
            async for chunk in communicate.stream():
                if chunk["type"] == "audio":
                    chunks.append(chunk["data"])
            audio_bytes = b"".join(chunks)
            elapsed = (time.perf_counter() - t_start) * 1000
            logger.info(f"EdgeTTS ({voice}): {elapsed:.0f}ms for {len(text)} chars ({len(audio_bytes)} bytes)")
            return audio_bytes
        except Exception as e:
            logger.error(f"EdgeTTS synthesis failed: {e}", exc_info=True)
            return b""


class KokoroTTS(TTSEngine):
    """
    Kokoro TTS — local, offline, free.
    82M params, runs on CPU, sounds surprisingly good.
    Model files auto-download on first use (~82MB).
    """

    def __init__(self):
        from kokoro_onnx import Kokoro

        _CACHE_DIR.mkdir(parents=True, exist_ok=True)
        model_path = _CACHE_DIR / "kokoro-v1.0.onnx"
        voices_path = _CACHE_DIR / "voices-v1.0.bin"

        logger.info("Loading Kokoro TTS model...")
        t_start = time.perf_counter()

        # If files don't exist locally, let Kokoro try auto-download
        # or download from HuggingFace
        if not model_path.exists() or not voices_path.exists():
            logger.info("Model files not found, downloading (~82MB)...")
            self._download_models(model_path, voices_path)

        self._kokoro = Kokoro(str(model_path), str(voices_path))
        self._voice = settings.kokoro_voice
        self._kannada_tts = EdgeTTS(voice="kn-IN-GaganNeural")

        elapsed = time.perf_counter() - t_start
        logger.info(f"Kokoro TTS loaded in {elapsed:.1f}s (voice: {self._voice})")

    def _download_models(self, model_path: Path, voices_path: Path):
        """Download model files from GitHub releases."""
        import ssl
        import urllib.request

        # Handle SSL certificate verification
        try:
            import certifi
            ssl_context = ssl.create_default_context(cafile=certifi.where())
        except ImportError:
            ssl_context = ssl.create_default_context()

        base_url = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0"

        for filename, path in [
            ("kokoro-v1.0.onnx", model_path),
            ("voices-v1.0.bin", voices_path),
        ]:
            if not path.exists():
                url = f"{base_url}/{filename}"
                logger.info(f"  Downloading {filename}...")
                req = urllib.request.Request(url)
                with urllib.request.urlopen(req, context=ssl_context) as resp:
                    with open(path, "wb") as f:
                        while True:
                            chunk = resp.read(8192)
                            if not chunk:
                                break
                            f.write(chunk)
                logger.info(f"  Saved to {path}")

    async def synthesize(self, text: str) -> bytes:
        """Synthesize text to WAV bytes without blocking the asyncio event loop."""
        import asyncio

        if not text or not text.strip():
            return b""

        if contains_kannada(text):
            logger.info(f"Kannada script detected in Kokoro TTS input ({len(text)} chars). Routing to EdgeTTS.")
            return await self._kannada_tts.synthesize(text)

        if contains_unsupported_script(text):
            logger.warning(
                f"Unsupported Indic script detected in Kokoro TTS input ({len(text)} chars). "
                f"Skipping audio synthesis to prevent garbled distortion."
            )
            return b""

        t_start = time.perf_counter()

        def _generate():
            samples, sample_rate = self._kokoro.create(
                text, voice=self._voice, speed=1.0, lang="en-us"
            )
            wav_buffer = io.BytesIO()
            sf.write(wav_buffer, samples, sample_rate, format="WAV", subtype="PCM_16")
            return wav_buffer.getvalue()

        wav_bytes = await asyncio.to_thread(_generate)
        elapsed = (time.perf_counter() - t_start) * 1000
        logger.info(f"Kokoro TTS: {elapsed:.0f}ms for {len(text)} chars")

        return wav_bytes


class CartesiaTTS(TTSEngine):
    """
    Cartesia Sonic TTS — streaming API.
    Lower latency than local for sentence-level chunks.
    """

    def __init__(self):
        if not settings.cartesia_api_key:
            raise ValueError("CARTESIA_API_KEY not set.")

        from cartesia import AsyncCartesia

        self._client = AsyncCartesia(api_key=settings.cartesia_api_key)
        self._voice_id = settings.cartesia_voice_id
        self._model_id = settings.cartesia_model_id
        self._kannada_tts = EdgeTTS(voice="kn-IN-GaganNeural")

    async def synthesize(self, text: str) -> bytes:
        """Synthesize text via Cartesia API, return WAV bytes."""
        if not text or not text.strip():
            return b""

        if contains_kannada(text):
            logger.info(f"Kannada script detected in Cartesia TTS input ({len(text)} chars). Routing to EdgeTTS.")
            return await self._kannada_tts.synthesize(text)

        if contains_unsupported_script(text):
            logger.warning(
                f"Unsupported Indic script detected in Cartesia TTS input ({len(text)} chars). "
                f"Skipping audio synthesis to prevent garbled distortion."
            )
            return b""

        t_start = time.perf_counter()

        model_id = self._model_id if self._model_id in ("sonic-2", "sonic-preview") else "sonic-2"
        res = await self._client.tts.generate(
            model_id=model_id,
            transcript=text,
            voice={"mode": "id", "id": self._voice_id},
            output_format={
                "container": "wav",
                "encoding": "pcm_s16le",
                "sample_rate": 24000,
            },
        )
        audio_data = await res.read()

        elapsed = (time.perf_counter() - t_start) * 1000
        logger.info(f"Cartesia TTS: {elapsed:.0f}ms for {len(text)} chars")

        return audio_data


def get_tts_engine() -> TTSEngine:
    """Factory: Cartesia if keyed, else Kokoro when local TTS is on, else free EdgeTTS."""
    if settings.cartesia_api_key:
        try:
            return CartesiaTTS()
        except Exception as e:
            logger.warning(f"CartesiaTTS init failed ({e}), falling back")

    if settings.use_local_tts:
        try:
            return KokoroTTS()
        except Exception as e:
            logger.warning(f"KokoroTTS failed ({e}), falling back to EdgeTTS")

    return EdgeTTS()
