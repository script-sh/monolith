"""Pytest imports this package before conftest, so Settings() sees these defaults."""

import os

os.environ.setdefault("JWT_SECRET_KEY", "test-secret-not-for-production-0123456789")
os.environ.setdefault("BCRYPT_ROUNDS", "4")
