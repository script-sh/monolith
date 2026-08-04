"""All constructions pass _env_file=None so a local .env cannot affect the result."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from src.app.core.config.settings import CookieSettings, SecuritySettings, Settings

VALID_SECRET = "x" * 32


def test_security_settings_read_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JWT_SECRET_KEY", VALID_SECRET)
    monkeypatch.setenv("ACCESS_TOKEN_TTL_SECONDS", "60")
    monkeypatch.setenv("BCRYPT_ROUNDS", "5")

    security = SecuritySettings(_env_file=None)

    assert security.jwt_secret_key.get_secret_value() == VALID_SECRET
    assert security.access_token_ttl_seconds == 60
    assert security.bcrypt_rounds == 5
    assert security.jwt_algorithm == "HS256"


def test_a_missing_secret_is_a_startup_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("JWT_SECRET_KEY", raising=False)

    with pytest.raises(ValidationError) as exc_info:
        SecuritySettings(_env_file=None)

    assert "jwt_secret_key" in str(exc_info.value).lower()


def test_a_short_secret_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JWT_SECRET_KEY", "x" * 31)

    with pytest.raises(ValidationError):
        SecuritySettings(_env_file=None)


def test_the_secret_is_not_exposed_by_repr(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JWT_SECRET_KEY", VALID_SECRET)

    security = SecuritySettings(_env_file=None)

    assert VALID_SECRET not in repr(security)
    assert VALID_SECRET not in str(security)


@pytest.mark.parametrize("algorithm", ["none", "RS256", "hs256", "", "HS512", "HS384"])
def test_unsupported_algorithms_are_rejected(
    monkeypatch: pytest.MonkeyPatch, algorithm: str
) -> None:
    monkeypatch.setenv("JWT_SECRET_KEY", VALID_SECRET)
    monkeypatch.setenv("JWT_ALGORITHM", algorithm)

    with pytest.raises(ValidationError):
        SecuritySettings(_env_file=None)


@pytest.mark.parametrize("rounds", ["3", "32", "0", "-1"])
def test_bcrypt_rounds_outside_bcrypts_own_bounds_are_rejected(
    monkeypatch: pytest.MonkeyPatch, rounds: str
) -> None:
    monkeypatch.setenv("JWT_SECRET_KEY", VALID_SECRET)
    monkeypatch.setenv("BCRYPT_ROUNDS", rounds)

    with pytest.raises(ValidationError):
        SecuritySettings(_env_file=None)


def test_access_lifetime_must_be_shorter_than_refresh(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JWT_SECRET_KEY", VALID_SECRET)
    monkeypatch.setenv("ACCESS_TOKEN_TTL_SECONDS", "3600")
    monkeypatch.setenv("REFRESH_TOKEN_TTL_SECONDS", "900")

    with pytest.raises(ValidationError, match="shorter than"):
        SecuritySettings(_env_file=None)


def test_cookie_defaults_are_same_site_and_scoped_to_the_auth_path() -> None:
    cookies = CookieSettings(_env_file=None)

    assert cookies.name == "refresh_token"
    assert cookies.secure is True
    assert cookies.samesite == "strict"
    assert cookies.path == "/api/v1/auth"
    assert cookies.domain is None


@pytest.mark.parametrize("domain", ["", "   "])
def test_a_blank_cookie_domain_is_treated_as_unset(
    monkeypatch: pytest.MonkeyPatch, domain: str
) -> None:
    monkeypatch.setenv("REFRESH_COOKIE_DOMAIN", domain)

    assert CookieSettings(_env_file=None).domain is None


def test_a_real_cookie_domain_is_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REFRESH_COOKIE_DOMAIN", " script.sh ")

    assert CookieSettings(_env_file=None).domain == "script.sh"


def test_samesite_none_without_secure_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REFRESH_COOKIE_SAMESITE", "none")
    monkeypatch.setenv("REFRESH_COOKIE_SECURE", "false")

    with pytest.raises(ValidationError, match="requires REFRESH_COOKIE_SECURE"):
        CookieSettings(_env_file=None)


def test_samesite_none_with_secure_is_allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REFRESH_COOKIE_SAMESITE", "none")
    monkeypatch.setenv("REFRESH_COOKIE_SECURE", "true")

    assert CookieSettings(_env_file=None).samesite == "none"


def test_settings_compose_every_section() -> None:
    loaded = Settings()

    assert loaded.database.url.startswith("postgresql+psycopg://")
    assert loaded.security.jwt_algorithm == "HS256"
    assert loaded.security.bcrypt_rounds == 4
    assert loaded.cookies.samesite == "strict"
