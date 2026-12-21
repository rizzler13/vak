"""
vāk — Per-user Google OAuth

Each user connects their own Google account. Refresh tokens are stored
encrypted (Fernet, key derived from APP_SECRET) in the shared database.
"""

import base64
import hashlib
import hmac
import json
import logging
import secrets
import time
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import urlencode

import httpx
from cryptography.fernet import Fernet

from app.config import settings
from app.storage.db import Database, get_db

logger = logging.getLogger("vak.google")

SCOPES = [
    "openid",
    "email",
    # Read the user's events; write only to the calendar Vāk creates
    "https://www.googleapis.com/auth/calendar.events.readonly",
    "https://www.googleapis.com/auth/calendar.app.created",
    # Read mail and create drafts. Vāk has no send tool.
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.compose",
]

_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
_TOKEN_URL = "https://oauth2.googleapis.com/token"
_REVOKE_URL = "https://oauth2.googleapis.com/revoke"
_STATE_TTL_S = 600


def is_configured() -> bool:
    return bool(settings.google_client_id and settings.google_client_secret and settings.app_secret)


def redirect_uri() -> str:
    return settings.public_base_url.rstrip("/") + "/api/v1/google/callback"


def _fernet() -> Fernet:
    key = hashlib.sha256(("token-encryption:" + settings.app_secret).encode()).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def _sign(payload: str) -> str:
    return hmac.new(("oauth-state:" + settings.app_secret).encode(), payload.encode(), hashlib.sha256).hexdigest()


def make_state(user_id: str) -> str:
    payload = base64.urlsafe_b64encode(
        json.dumps({"uid": user_id, "ts": int(time.time()), "n": secrets.token_hex(8)}).encode()
    ).decode()
    return f"{payload}.{_sign(payload)}"


def read_state(state: str) -> Optional[str]:
    """Returns the uid from a state we issued in the last 10 minutes, else None."""
    try:
        payload, sig = state.rsplit(".", 1)
        if not hmac.compare_digest(sig, _sign(payload)):
            return None
        data = json.loads(base64.urlsafe_b64decode(payload))
        if time.time() - data["ts"] > _STATE_TTL_S:
            return None
        return data["uid"]
    except Exception:
        return None


def auth_url(user_id: str) -> str:
    params = {
        "client_id": settings.google_client_id,
        "redirect_uri": redirect_uri(),
        "response_type": "code",
        "scope": " ".join(SCOPES),
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
        "state": make_state(user_id),
    }
    return f"{_AUTH_URL}?{urlencode(params)}"


class GoogleTokenStore:
    def __init__(self, db: Optional[Database] = None):
        self.db = db or get_db()
        with self.db.connection() as conn:
            conn.execute("""
            CREATE TABLE IF NOT EXISTS oauth_tokens (
                user_id TEXT NOT NULL,
                provider TEXT NOT NULL,
                token_enc TEXT NOT NULL,
                email TEXT,
                scopes TEXT,
                extra_json TEXT NOT NULL DEFAULT '{}',
                updated_at TEXT NOT NULL,
                PRIMARY KEY (user_id, provider)
            );
            """)

    def save(self, user_id: str, token: dict, email: str = "", extra: Optional[dict] = None):
        enc = _fernet().encrypt(json.dumps(token).encode()).decode()
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT extra_json FROM oauth_tokens WHERE user_id = ? AND provider = 'google';", (user_id,)
            ).fetchone()
            merged = {**(json.loads(row["extra_json"]) if row else {}), **(extra or {})}
            conn.execute(
                """INSERT INTO oauth_tokens (user_id, provider, token_enc, email, scopes, extra_json, updated_at)
                VALUES (?, 'google', ?, ?, ?, ?, ?)
                ON CONFLICT(user_id, provider) DO UPDATE SET
                    token_enc = excluded.token_enc,
                    email = COALESCE(NULLIF(excluded.email, ''), oauth_tokens.email),
                    scopes = excluded.scopes, extra_json = excluded.extra_json, updated_at = excluded.updated_at;""",
                (user_id, enc, email, token.get("scope", ""), json.dumps(merged), datetime.now(timezone.utc).isoformat()),
            )

    def load(self, user_id: str) -> Optional[dict]:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT token_enc, email, scopes, extra_json FROM oauth_tokens WHERE user_id = ? AND provider = 'google';",
                (user_id,),
            ).fetchone()
        if not row:
            return None
        try:
            token = json.loads(_fernet().decrypt(row["token_enc"].encode()))
        except Exception:
            logger.error(f"Could not decrypt Google token for {user_id} (APP_SECRET changed?)")
            return None
        return {"token": token, "email": row["email"], "scopes": row["scopes"], "extra": json.loads(row["extra_json"])}

    def set_extra(self, user_id: str, **values):
        record = self.load(user_id)
        if record:
            self.save(user_id, record["token"], extra=values)

    def delete(self, user_id: str):
        with self.db.connection() as conn:
            conn.execute("DELETE FROM oauth_tokens WHERE user_id = ? AND provider = 'google';", (user_id,))


_store: Optional[GoogleTokenStore] = None


def get_token_store() -> GoogleTokenStore:
    global _store
    if _store is None:
        _store = GoogleTokenStore()
    return _store


async def exchange_code(user_id: str, code: str) -> str:
    """Swaps the auth code for tokens and stores them. Returns the Google email."""
    async with httpx.AsyncClient(timeout=15.0) as client:
        res = await client.post(_TOKEN_URL, data={
            "code": code,
            "client_id": settings.google_client_id,
            "client_secret": settings.google_client_secret,
            "redirect_uri": redirect_uri(),
            "grant_type": "authorization_code",
        })
    res.raise_for_status()
    token = res.json()
    token["expires_at"] = time.time() + token.get("expires_in", 3600) - 60
    email = ""
    if token.get("id_token"):
        # Came straight from Google's token endpoint over TLS; only the email is read
        import jwt
        email = jwt.decode(token["id_token"], options={"verify_signature": False}).get("email", "")
    store = get_token_store()
    previous = store.load(user_id)
    if not token.get("refresh_token") and previous:
        token["refresh_token"] = previous["token"].get("refresh_token")
    store.save(user_id, token, email=email)
    return email


async def access_token(user_id: str) -> Optional[str]:
    """A valid access token for the user, refreshing if needed. None if not connected."""
    store = get_token_store()
    record = store.load(user_id)
    if not record:
        return None
    token = record["token"]
    if token.get("access_token") and token.get("expires_at", 0) > time.time():
        return token["access_token"]
    if not token.get("refresh_token"):
        return None
    async with httpx.AsyncClient(timeout=15.0) as client:
        res = await client.post(_TOKEN_URL, data={
            "client_id": settings.google_client_id,
            "client_secret": settings.google_client_secret,
            "refresh_token": token["refresh_token"],
            "grant_type": "refresh_token",
        })
    if res.status_code != 200:
        # invalid_grant: revoked, or expired (testing-mode apps expire refresh tokens after 7 days)
        logger.warning(f"Google token refresh failed for {user_id}: {res.text[:200]}")
        if "invalid_grant" in res.text:
            store.delete(user_id)
        return None
    fresh = res.json()
    token.update(access_token=fresh["access_token"], expires_at=time.time() + fresh.get("expires_in", 3600) - 60)
    store.save(user_id, token)
    return token["access_token"]


async def disconnect(user_id: str):
    store = get_token_store()
    record = store.load(user_id)
    if record:
        revoke = record["token"].get("refresh_token") or record["token"].get("access_token")
        if revoke:
            try:
                async with httpx.AsyncClient(timeout=10.0) as client:
                    await client.post(_REVOKE_URL, data={"token": revoke})
            except Exception as e:
                logger.warning(f"Google revoke failed: {e}")
    store.delete(user_id)
