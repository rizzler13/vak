"""
Keep tests off the production database: an empty env var overrides the
Turso URL from .env, so the default store falls back to local SQLite.
"""

import os

os.environ["TURSO_DATABASE_URL"] = ""
os.environ["TURSO_AUTH_TOKEN"] = ""
