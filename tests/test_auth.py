"""
Firebase ID token verification and the identity middleware.
"""

import asyncio
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from pydantic import BaseModel

import app.auth as auth
from app.config import settings

PROJECT = "project-vak"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def make_token(uid="user_1", aud=PROJECT, exp_in=3600, kid="k1"):
    now = int(time.time())
    claims = {"sub": uid, "aud": aud, "iss": f"https://securetoken.google.com/{aud}", "iat": now, "exp": now + exp_in}
    return jwt.encode(claims, KEY, algorithm="RS256", headers={"kid": kid})


async def fake_keys():
    return {"k1": KEY.public_key()}


class TestVerifyToken(unittest.TestCase):
    def setUp(self):
        patches = [
            mock.patch.object(auth, "_public_keys", fake_keys),
            mock.patch.object(settings, "firebase_project_id", PROJECT),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def verify(self, token):
        return asyncio.run(auth.verify_firebase_token(token))

    def test_valid_token(self):
        self.assertEqual(self.verify(make_token("abc")), "abc")

    def test_rejects_other_project_expired_and_unknown_key(self):
        self.assertIsNone(self.verify(make_token(aud="someone-else")))
        self.assertIsNone(self.verify(make_token(exp_in=-10)))
        self.assertIsNone(self.verify(make_token(kid="nope")))
        self.assertIsNone(self.verify("garbage"))

    def test_resolve_uid_trusts_raw_uid_only_outside_production(self):
        with mock.patch.object(settings, "environment", "development"):
            self.assertEqual(asyncio.run(auth.resolve_uid(None, "guest")), "guest")
        with mock.patch.object(settings, "environment", "production"):
            self.assertIsNone(asyncio.run(auth.resolve_uid(None, "victim")))
            self.assertEqual(asyncio.run(auth.resolve_uid(make_token("me"), "victim")), "me")


class Body(BaseModel):
    user_id: str
    note: str = ""


def make_app():
    app = FastAPI()
    app.add_middleware(auth.IdentityMiddleware)

    @app.get("/api/v1/whoami")
    async def whoami(user_id: str):
        return {"user_id": user_id}

    @app.post("/api/v1/things")
    async def things(body: Body):
        return body.model_dump()

    @app.get("/sessions/auth-config")
    async def public():
        return {"ok": True}

    @app.get("/test/")
    async def static():
        return {"ok": True}

    return app


class TestIdentityMiddleware(unittest.TestCase):
    def setUp(self):
        patches = [
            mock.patch.object(auth, "_public_keys", fake_keys),
            mock.patch.object(settings, "firebase_project_id", PROJECT),
            mock.patch.object(settings, "environment", "production"),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.client = TestClient(make_app())

    def test_requires_token_on_user_routes(self):
        self.assertEqual(self.client.get("/api/v1/whoami?user_id=victim").status_code, 401)
        self.assertEqual(self.client.get("/sessions/auth-config").status_code, 200)
        self.assertEqual(self.client.get("/test/").status_code, 200)

    def test_query_identity_is_replaced_with_verified_uid(self):
        res = self.client.get("/api/v1/whoami?user_id=victim", headers={"Authorization": f"Bearer {make_token('me')}"})
        self.assertEqual(res.json(), {"user_id": "me"})

    def test_body_identity_is_replaced_with_verified_uid(self):
        res = self.client.post("/api/v1/things", json={"user_id": "victim", "note": "hi"},
                               headers={"Authorization": f"Bearer {make_token('me')}"})
        self.assertEqual(res.json(), {"user_id": "me", "note": "hi"})

    def test_development_passes_through(self):
        with mock.patch.object(settings, "environment", "development"):
            res = TestClient(make_app()).get("/api/v1/whoami?user_id=guest")
        self.assertEqual(res.json(), {"user_id": "guest"})


if __name__ == "__main__":
    unittest.main()
