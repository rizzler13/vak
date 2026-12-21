"""
vāk — Configuration
Loads settings from .env at project root.
"""

from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict


# Resolve .env from project root (two levels up from this file)
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
_ENV_FILE = _PROJECT_ROOT / ".env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(_ENV_FILE),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- API Keys ---
    groq_api_key: str = ""
    deepgram_api_key: str = ""
    cartesia_api_key: str = ""
    cerebras_api_key: str = ""
    openrouter_api_key: str = ""

    # --- STT ---
    use_local_stt: bool = False  # Deepgram by default (faster)
    whisper_model: str = "base"  # base, small, medium for mlx-whisper

    # --- TTS ---
    use_local_tts: bool = True  # Kokoro by default (free)
    kokoro_voice: str = "af_heart"  # Kokoro voice preset
    edge_voice_en: str = "en-IN-NeerjaNeural"
    edge_voice_hi: str = "hi-IN-SwaraNeural"
    edge_voice_kn: str = "kn-IN-SapnaNeural"
    cartesia_voice_id: str = "a0e99841-438c-4a64-b679-ae501e7d6091"  # Cartesia voice
    cartesia_model_id: str = "sonic-2"

    # --- LLM ---
    groq_model: str = "qwen/qwen3.8-27b"
    # Tried in order for agent tool turns (each Groq model has its own free quota)
    groq_tool_models: str = "openai/gpt-oss-120b,openai/gpt-oss-20b"
    # Optional free fallback: Google AI Studio key (OpenAI-compatible endpoint)
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.5-flash"
    cerebras_model: str = "qwen-3.8-27b"
    openrouter_model: str = "google/gemini-2.5-flash"

    # --- Server ---
    host: str = "0.0.0.0"
    port: int = 8000
    allowed_origins: list[str] = [
        "http://localhost:8000",
        "http://127.0.0.1:8000",
        "http://localhost:3000",
        "http://127.0.0.1:3000",
    ]

    # Frontend directory served at /test (dist_web = production bundle)
    web_dir: str = "web_test"

    # Timezone used to resolve "today"/"tomorrow" (server runs in UTC)
    user_timezone: str = "Asia/Kolkata"

    # --- Environment ---
    environment: str = "development"

    # --- Database (Turso / libsql). Empty = local SQLite file ---
    turso_database_url: str = ""
    turso_auth_token: str = ""

    # --- Firebase Client Config (delivered dynamically via API) ---
    firebase_project_id: str = "project-vak"
    firebase_app_id: str = "1:953057699349:web:c863f222d30d17a33fd01c"
    firebase_storage_bucket: str = "project-vak.firebasestorage.app"
    firebase_api_key: str = ""
    firebase_auth_domain: str = "project-vak.firebaseapp.com"
    firebase_messaging_sender_id: str = "953057699349"
    firebase_measurement_id: str = ""
    # --- Telegram Bot & Messaging ---
    telegram_bot_token: str = ""
    telegram_webhook_secret: str = ""

    # --- Google OAuth (per-user Calendar + Gmail) ---
    google_client_id: str = ""
    google_client_secret: str = ""
    public_base_url: str = "http://localhost:8000"  # used for the OAuth redirect
    app_secret: str = ""  # signs OAuth state and encrypts stored tokens
    cron_secret: str = ""  # required header (X-Cron-Secret) for cron-triggered endpoints

    # --- Google Calendar (legacy single-token mode) ---
    google_calendar_credentials_json: str = ""
    google_calendar_token_json: str = ""

    # --- Notion Integration ---
    notion_api_key: str = ""
    notion_database_id: str = ""
    notion_page_id: str = ""

    # --- Tunable Policies (§7, §11, §14) ---
    nudge_max_daily_events: int = 2  # Max event nudges/day (TUNABLE §7)
    audio_retention_days: int = 0    # Ephemeral 0-day retention default (TUNABLE §11)
    daily_cost_ceiling_usd: float = 0.10  # Max daily token cost ceiling per user (TUNABLE §14)
    tele_manas_helpline: str = "14416"    # India Tele-MANAS toll-free crisis helpline (§11)

    def validate_keys(self) -> dict[str, bool]:
        """Check which API keys are configured."""
        return {
            "groq": bool(self.groq_api_key),
            "deepgram": bool(self.deepgram_api_key),
            "cartesia": bool(self.cartesia_api_key),
            "cerebras": bool(self.cerebras_api_key),
            "openrouter": bool(self.openrouter_api_key),
            "telegram": bool(self.telegram_bot_token),
            "google_calendar": bool(self.google_calendar_token_json or self.google_calendar_credentials_json),
            "notion": bool(self.notion_api_key),
            "google_oauth": bool(self.google_client_id and self.google_client_secret and self.app_secret),
            "turso": bool(self.turso_database_url),
        }


# Singleton
settings = Settings()
