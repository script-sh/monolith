"""`DEPLOY_SPEC.md` P13: the settings no longer demand the API's own secrets, so the API's
lifespan builds what needs them; half a credential must stop the boot, not the first request."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import SecretStr

from src.app.core.config.settings import EmailSettings, OAuthSettings, SecuritySettings, Settings
from src.app.core.di.container import make_container
from src.app.presentation.api.lifespan import _assert_secrets_for_this_process

KEY = SecretStr("k" * 32)


def _settings(**changes: Any) -> Settings:
    parts: dict[str, Any] = {
        "security": SecuritySettings(_env_file=None, JWT_SECRET_KEY=KEY),
        "email": EmailSettings(
            _env_file=None, EMAIL_BACKEND="smtp", SMTP_USER="mailer", SMTP_PASSWORD=SecretStr("pw")
        ),
        "oauth": OAuthSettings(_env_file=None),
    }
    parts.update(changes)
    return Settings(_env_file=None, **parts)


async def _boot(settings: Settings) -> None:
    container = make_container(settings)
    app: Any = SimpleNamespace(state=SimpleNamespace(dishka_container=container))
    try:
        await _assert_secrets_for_this_process(app)
    finally:
        await container.close()


async def test_a_whole_configuration_boots() -> None:
    await _boot(_settings())


@pytest.mark.parametrize(
    "changes",
    [
        {"security": None},
        {"email": EmailSettings(_env_file=None, EMAIL_BACKEND="smtp", SMTP_USER="mailer")},
        {"oauth": OAuthSettings(_env_file=None, GITHUB_CLIENT_ID="id")},
        {"oauth": OAuthSettings(_env_file=None, GOOGLE_CLIENT_SECRET=SecretStr("secret"))},
    ],
    ids=["no-signing-key", "smtp-without-password", "github-id-only", "google-secret-only"],
)
async def test_a_missing_or_half_credential_stops_the_boot(
    monkeypatch: pytest.MonkeyPatch, changes: dict[str, Any]
) -> None:
    monkeypatch.delenv("JWT_SECRET_KEY", raising=False)
    if "security" in changes:
        changes = {"security": SecuritySettings(_env_file=None)}
    with pytest.raises(ValueError, match=r"must|requires"):
        await _boot(_settings(**changes))
