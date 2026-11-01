"""Pytest imports this package before conftest, so Settings() sees these defaults."""

import os

from pydantic_settings import BaseSettings

os.environ.setdefault("JWT_SECRET_KEY", "test-secret-not-for-production-0123456789")
os.environ.setdefault("BCRYPT_ROUNDS", "4")
# TestClient sends `Host: testserver`, which TrustedHostMiddleware would otherwise 400.
# Listed explicitly rather than loosening the production default to "*".
os.environ.setdefault("ALLOWED_HOSTS", "testserver,localhost,127.0.0.1")

from src.app.core.config import settings as settings_module


def _settings_classes(root: type[BaseSettings]) -> list[type[BaseSettings]]:
    found: list[type[BaseSettings]] = []
    for subclass in root.__subclasses__():
        found.append(subclass)
        found.extend(_settings_classes(subclass))
    return found


for _model in _settings_classes(BaseSettings):
    if _model.__module__ == settings_module.__name__:
        _model.model_config["env_file"] = None
