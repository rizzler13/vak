"""
vāk — Request identity

The user id comes from a verified Firebase ID token, never from a client-supplied
uid. Outside production, a plain uid is still accepted so local guest mode and
tests keep working.
"""

import json
import logging
import re
import time
from typing import Optional
from urllib.parse import parse_qsl, urlencode

import httpx
import jwt
from cryptography.x509 import load_pem_x509_certificate
from fastapi import HTTPException, Request

from app.config import settings

logger = logging.getLogger("vak.auth")

_CERTS_URL = "https://www.googleapis.com/robot/v1/metadata/x509/securetoken@system.gserviceaccount.com"
_certs: dict[str, object] = {}
_certs_expiry = 0.0


async def _public_keys() -> dict[str, object]:
    global _certs, _certs_expiry
    if _certs and time.time() < _certs_expiry:
        return _certs
    async with httpx.AsyncClient(timeout=10.0) as client:
        res = await client.get(_CERTS_URL)
        res.raise_for_status()
    max_age = re.search(r"max-age=(\d+)", res.headers.get("cache-control", ""))
    _certs_expiry = time.time() + (int(max_age.group(1)) if max_age else 3600)
    _certs = {kid: load_pem_x509_certificate(pem.encode()).public_key() for kid, pem in res.json().items()}
    return _certs


async def verify_firebase_token(token: str) -> Optional[str]:
    """Returns the Firebase uid for a valid ID token, else None."""
    if not token:
        return None
    try:
        kid = jwt.get_unverified_header(token).get("kid")
        key = (await _public_keys()).get(kid)
        if key is None:
            return None
        project = settings.firebase_project_id
        claims = jwt.decode(
            token,
            key=key,
            algorithms=["RS256"],
            audience=project,
            issuer=f"https://securetoken.google.com/{project}",
        )
        return claims.get("sub") or None
    except Exception as e:
        logger.info(f"Rejected Firebase token: {e}")
        return None


async def resolve_uid(token: Optional[str], uid_param: Optional[str]) -> Optional[str]:
    """Verified uid from the token; the raw uid is only trusted outside production."""
    uid = await verify_firebase_token(token) if token else None
    if uid:
        return uid
    if settings.environment != "production":
        return uid_param
    return None


def _bearer(request: Request) -> Optional[str]:
    header = request.headers.get("authorization", "")
    return header[7:].strip() if header.lower().startswith("bearer ") else None


async def require_uid(request: Request) -> str:
    """FastAPI dependency: the caller's uid, or 401."""
    uid = await resolve_uid(
        _bearer(request) or request.query_params.get("token"),
        request.query_params.get("uid") or request.query_params.get("user_id"),
    )
    if not uid:
        raise HTTPException(status_code=401, detail="Sign in required")
    return uid


# Paths that act on a user's data. Telegram and the OAuth callback carry their own proof;
# the nudge trigger is called by cron with CRON_SECRET.
_PROTECTED_PREFIXES = ("/api/v1/", "/sessions", "/user/", "/proxy-test")
_PUBLIC_PATHS = {
    "/sessions/auth-config",
    "/api/v1/telegram/webhook",
    "/api/v1/google/callback",
    "/api/v1/notifications/nudge",
}
_IDENTITY_KEYS = ("uid", "user_id")


class IdentityMiddleware:
    """
    In production, requires a valid Firebase ID token on user-data routes and
    overwrites any uid/user_id in the query string or JSON body with the verified
    uid, so a client can't act as someone else by editing a parameter.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if (
            scope["type"] != "http"
            or settings.environment != "production"
            or scope.get("method") == "OPTIONS"
            or path in _PUBLIC_PATHS
            or not path.startswith(_PROTECTED_PREFIXES)
        ):
            return await self.app(scope, receive, send)

        headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
        query = parse_qsl(scope.get("query_string", b"").decode(), keep_blank_values=True)
        auth = headers.get("authorization", "")
        token = auth[7:].strip() if auth.lower().startswith("bearer ") else dict(query).get("token")
        uid = await verify_firebase_token(token) if token else None

        if not uid:
            await send({"type": "http.response.start", "status": 401,
                        "headers": [(b"content-type", b"application/json")]})
            await send({"type": "http.response.body", "body": b'{"detail":"Sign in required"}'})
            return

        query = [(k, uid if k in _IDENTITY_KEYS else v) for k, v in query if k != "token"]
        scope = dict(scope, query_string=urlencode(query).encode())
        scope.setdefault("state", {})["uid"] = uid

        if "application/json" not in headers.get("content-type", ""):
            return await self.app(scope, receive, send)

        # Rewrite identity fields in the JSON body
        chunks = []
        while True:
            message = await receive()
            chunks.append(message.get("body", b""))
            if not message.get("more_body"):
                break
        raw = b"".join(chunks)
        try:
            data = json.loads(raw or b"null")
            if isinstance(data, dict) and any(k in data for k in _IDENTITY_KEYS):
                for k in _IDENTITY_KEYS:
                    if k in data:
                        data[k] = uid
                raw = json.dumps(data).encode()
        except ValueError:
            pass
        scope["headers"] = [(k, v) for k, v in scope["headers"] if k.lower() != b"content-length"] + [
            (b"content-length", str(len(raw)).encode())
        ]

        replayed = False

        async def replay():
            nonlocal replayed
            if replayed:
                return await receive()
            replayed = True
            return {"type": "http.request", "body": raw, "more_body": False}

        return await self.app(scope, replay, send)
