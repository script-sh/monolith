"""All constructions pass _env_file=None so a local .env cannot affect the result."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError

from src.app.core.config.settings import (
    CookieSettings,
    DatabaseSettings,
    GenerationSettings,
    PlatformSettings,
    RedisSettings,
    SecuritySettings,
    Settings,
    SigningSettings,
    ThrottleSettings,
)
from src.app.infrastructure.security.jwt_provider import JwtTokenService

VALID_SECRET = "x" * 32


def test_a_missing_signing_key_stops_the_token_service_not_the_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`DEPLOY_SPEC.md` P13: the worker and mcp do not mount the key and must still start."""
    monkeypatch.delenv("JWT_SECRET_KEY", raising=False)
    monkeypatch.delenv("JWT_KEYS", raising=False)
    security = SecuritySettings(_env_file=None)

    with pytest.raises(ValueError, match="JWT_SECRET_KEY"):
        JwtTokenService(security)


@pytest.mark.parametrize(
    ("backend", "refused"), [("console", True), ("smtp", False)], ids=["console", "smtp"]
)
def test_production_refuses_console_mail_and_needs_no_smtp_password_to_load(
    monkeypatch: pytest.MonkeyPatch, backend: str, refused: bool
) -> None:
    """smtp without a password is the mcp container in production: it loads, and only the
    sender, which it never builds, would refuse."""
    monkeypatch.delenv("SMTP_PASSWORD", raising=False)
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("EMAIL_BACKEND", backend)
    monkeypatch.setenv("SMTP_USER", "mailer")

    if refused:
        with pytest.raises(ValidationError, match="APP_ENV=production"):
            Settings(_env_file=None)
    else:
        assert Settings(_env_file=None).email.smtp_password is None


def test_a_short_secret_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JWT_SECRET_KEY", "x" * 31)

    with pytest.raises(ValidationError):
        SecuritySettings(_env_file=None)


def test_the_secret_is_not_exposed_by_repr(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JWT_SECRET_KEY", VALID_SECRET)

    security = SecuritySettings(_env_file=None)

    assert VALID_SECRET not in repr(security)
    assert VALID_SECRET not in str(security)


@pytest.mark.parametrize("algorithm", ["none", "hs256"])
def test_unsupported_algorithms_are_rejected(
    monkeypatch: pytest.MonkeyPatch, algorithm: str
) -> None:
    monkeypatch.setenv("JWT_SECRET_KEY", VALID_SECRET)
    monkeypatch.setenv("JWT_ALGORITHM", algorithm)

    with pytest.raises(ValidationError):
        SecuritySettings(_env_file=None)


@pytest.mark.parametrize("rounds", ["3", "32"])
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


@pytest.mark.parametrize("domain", ["   "])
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


def test_the_database_url_carries_the_sslmode() -> None:
    database = DatabaseSettings(_env_file=None, POSTGRES_SSLMODE="require")

    assert database.url.endswith("?sslmode=require")


@pytest.mark.parametrize("mode", ["", "required"])
def test_an_unknown_sslmode_is_rejected(mode: str) -> None:
    with pytest.raises(ValidationError):
        DatabaseSettings(_env_file=None, POSTGRES_SSLMODE=mode)


def test_url_credentials_are_percent_encoded() -> None:
    """An unquoted @ or / in a generated password silently reshapes the whole URL."""
    database = DatabaseSettings(
        _env_file=None,
        POSTGRES_USER="app@tenant",
        POSTGRES_PASSWORD=SecretStr("p@ss/w:rd?x"),
    )

    assert "app%40tenant:p%40ss%2Fw%3Ard%3Fx@" in database.url


def test_the_migrator_url_falls_back_to_the_runtime_role_when_unset() -> None:
    database = DatabaseSettings(_env_file=None)

    assert database.migrator_url == database.url


def test_the_migrator_url_uses_the_owner_when_configured() -> None:
    database = DatabaseSettings(
        _env_file=None,
        POSTGRES_USER="app_role",
        POSTGRES_MIGRATOR_USER="owner_role",
        POSTGRES_MIGRATOR_PASSWORD=SecretStr("owner-secret"),
    )

    assert "owner_role:owner-secret@" in database.migrator_url
    assert "app_role" not in database.migrator_url


def test_platform_defaults_are_the_closed_ones(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ALLOWED_HOSTS", raising=False)

    platform = PlatformSettings(_env_file=None)

    assert platform.enable_api_docs is False
    assert platform.trusted_proxy_hops == 0
    assert platform.allowed_hosts == ("localhost", "127.0.0.1")


def test_allowed_hosts_accepts_a_comma_separated_list_with_whitespace() -> None:
    platform = PlatformSettings(_env_file=None, ALLOWED_HOSTS=" api.script.sh , script.sh ,, ")

    assert platform.allowed_hosts == ("api.script.sh", "script.sh")


@pytest.mark.parametrize("value", ["", " , , "])
def test_an_effectively_empty_allowed_hosts_is_rejected(value: str) -> None:
    with pytest.raises(ValidationError, match="at least one host"):
        PlatformSettings(_env_file=None, ALLOWED_HOSTS=value)


@pytest.mark.parametrize("hops", ["-1"])
def test_a_negative_proxy_hop_count_is_rejected(hops: str) -> None:
    with pytest.raises(ValidationError):
        PlatformSettings(_env_file=None, TRUSTED_PROXY_HOPS=hops)


@pytest.mark.parametrize("size", ["0"])
def test_a_non_positive_body_limit_is_rejected(size: str) -> None:
    with pytest.raises(ValidationError):
        PlatformSettings(_env_file=None, MAX_REQUEST_BYTES=size)


def test_the_redis_url_has_no_credentials_when_no_password_is_set() -> None:
    redis = RedisSettings(_env_file=None, REDIS_HOST="cache", REDIS_PORT=6380, REDIS_DB=2)

    assert redis.url == "redis://cache:6380/2"


def test_the_redis_password_is_percent_encoded() -> None:
    redis = RedisSettings(_env_file=None, REDIS_PASSWORD=SecretStr("p@ss/w:rd"))

    assert "://:p%40ss%2Fw%3Ard@localhost:6379/0" in redis.url


def test_redis_tls_switches_the_scheme() -> None:
    assert RedisSettings(_env_file=None, REDIS_SSL=True).url.startswith("rediss://")


def test_a_backoff_base_above_its_cap_is_rejected() -> None:
    """Otherwise the first penalty is already capped and backoff is a fixed delay."""
    with pytest.raises(ValidationError, match="must not exceed"):
        ThrottleSettings(
            _env_file=None, LOGIN_BACKOFF_BASE_SECONDS=60, LOGIN_BACKOFF_MAX_SECONDS=10
        )


@pytest.mark.parametrize(
    "field",
    ["LOGIN_MAX_ACCOUNT_FAILURES"],
)
def test_a_limit_of_zero_is_rejected(field: str) -> None:
    """A zero limit would lock everyone out rather than reading as 'unlimited'."""
    with pytest.raises(ValidationError):
        ThrottleSettings.model_validate({field: 0})


class TestCorsOrigins:
    def test_a_comma_separated_list_is_split(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "http://localhost:3000, https://app.script.sh")

        assert PlatformSettings(_env_file=None).allowed_origins == (
            "http://localhost:3000",
            "https://app.script.sh",
        )

    @pytest.mark.parametrize("value", [" , "])
    def test_an_empty_value_means_no_browser_may_call_the_api(
        self, monkeypatch: pytest.MonkeyPatch, value: str
    ) -> None:
        """Unlike ALLOWED_HOSTS, empty is legitimate: a server-only deployment."""
        monkeypatch.setenv("CORS_ALLOWED_ORIGINS", value)

        assert PlatformSettings(_env_file=None).allowed_origins == ()

    @pytest.mark.parametrize("value", ["http://localhost:3000,*"])
    def test_a_wildcard_is_refused(self, monkeypatch: pytest.MonkeyPatch, value: str) -> None:
        """A browser discards a credentialed response carrying '*', so the refresh cookie
        would go missing with no error anywhere."""
        monkeypatch.setenv("CORS_ALLOWED_ORIGINS", value)

        with pytest.raises(ValidationError, match="wildcard"):
            PlatformSettings(_env_file=None)

    @pytest.mark.parametrize("origin", ["http://localhost:3000/", "localhost:3000"])
    def test_anything_that_is_not_a_bare_origin_is_refused(
        self, monkeypatch: pytest.MonkeyPatch, origin: str
    ) -> None:
        monkeypatch.setenv("CORS_ALLOWED_ORIGINS", origin)

        with pytest.raises(ValidationError, match="bare origin"):
            PlatformSettings(_env_file=None)

    @pytest.mark.parametrize("origin", ["https://app.script.sh"])
    def test_bare_origins_are_accepted(self, monkeypatch: pytest.MonkeyPatch, origin: str) -> None:
        monkeypatch.setenv("CORS_ALLOWED_ORIGINS", origin)

        assert PlatformSettings(_env_file=None).allowed_origins == (origin,)


class TestConsoleBaseUrl:
    def test_it_must_also_be_a_cors_origin(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Console calls with the refresh cookie; an origin the API does not allow gets a
        response the browser discards, and the handoff would fail with no error anywhere."""
        monkeypatch.setenv("CONSOLE_BASE_URL", "https://console.script.sh")
        monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "https://app.script.sh")

        with pytest.raises(ValidationError, match="CORS_ALLOWED_ORIGINS"):
            PlatformSettings(_env_file=None)

    @pytest.mark.parametrize("origin", ["https://console.script.sh/", "console.script.sh"])
    def test_anything_that_is_not_a_bare_origin_is_refused(
        self, monkeypatch: pytest.MonkeyPatch, origin: str
    ) -> None:
        monkeypatch.setenv("CONSOLE_BASE_URL", origin)
        monkeypatch.setenv("CORS_ALLOWED_ORIGINS", origin)

        with pytest.raises(ValidationError, match="bare origin"):
            PlatformSettings(_env_file=None)

    def test_unset_or_blank_means_no_console(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("CONSOLE_BASE_URL", " ")

        assert PlatformSettings(_env_file=None).console_base_url is None


def test_generation_is_off_unless_a_provider_is_named(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GENERATION_PROVIDER", raising=False)

    assert GenerationSettings(_env_file=None).provider == "disabled"


@pytest.mark.parametrize("key", [None, "   "])
def test_the_openai_provider_without_a_key_refuses_to_start(key: str | None) -> None:
    with pytest.raises(ValidationError, match="GENERATION_API_KEY"):
        GenerationSettings(
            _env_file=None,
            GENERATION_PROVIDER="openai",
            GENERATION_API_KEY=None if key is None else SecretStr(key),
        )


@pytest.mark.parametrize("key", ["ab" * 31, "zz" * 32])
def test_a_malformed_signing_key_stops_startup(monkeypatch: pytest.MonkeyPatch, key: str) -> None:
    """SIGNED_SCRIPTS_SPEC S1: present but unusable must not quietly mean "signing off"."""
    monkeypatch.setenv("SIGNING_KEY", key)

    with pytest.raises(ValidationError, match="64 hex"):
        SigningSettings(_env_file=None)


def test_a_blank_signing_key_is_signing_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SIGNING_KEY", "  ")

    assert SigningSettings(_env_file=None).key is None


def test_a_key_file_ending_in_a_newline_is_not_sent_with_it() -> None:
    """`echo key > secrets/generation_api_key` leaves a newline that would break the header."""
    settings = GenerationSettings(
        _env_file=None, GENERATION_PROVIDER="openai", GENERATION_API_KEY=SecretStr("sk-or-x\n")
    )

    assert settings.api_key is not None
    assert settings.api_key.get_secret_value() == "sk-or-x"


def _compose_secret_names() -> list[str]:
    makefile = (Path(__file__).parents[2] / "Makefile").read_text()
    names: list[str] = []
    for variable in ("SECRET_FILES", "PROVIDER_SECRET_FILES"):
        line = next(line for line in makefile.splitlines() if line.startswith(f"{variable} :="))
        names += line.split(":=", 1)[1].split()
    return names


def test_every_compose_secret_file_loads_into_the_settings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("JWT_SECRET_KEY", VALID_SECRET)
    names = _compose_secret_names()
    for name in names:
        (tmp_path / name).write_text("ab" * 32)

    Settings(_env_file=None, _secrets_dir=tmp_path)

    assert "assistant_key" in names
