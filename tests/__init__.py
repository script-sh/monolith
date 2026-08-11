"""Pytest imports this package before conftest, so Settings() sees these defaults."""

import os

os.environ.setdefault("JWT_SECRET_KEY", "test-secret-not-for-production-0123456789")
os.environ.setdefault("BCRYPT_ROUNDS", "4")
# TestClient sends `Host: testserver`, which TrustedHostMiddleware would otherwise 400.
# Listed explicitly rather than loosening the production default to "*".
os.environ.setdefault("ALLOWED_HOSTS", "testserver,localhost,127.0.0.1")
