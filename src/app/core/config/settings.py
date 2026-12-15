import os
import re
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from string import hexdigits
from typing import Annotated, Final, Literal, Self
from urllib.parse import quote, urlparse

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

_DEFAULT_SECRETS_DIR: Final = "/run/secrets"
_ENV_FILE: Final = ".env"

MIN_SIGNING_KEY_LENGTH: Final = 32
# Used when only JWT_SECRET_KEY is set, so a single-key deployment needs no kid of its own.
DEFAULT_KID: Final = "k1"
_KID_PATTERN: Final = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
HEX_KEY_LENGTH: Final = 64

SslMode = Literal["disable", "allow", "prefer", "require", "verify-ca", "verify-full"]


def _resolve_secrets_dir() -> str | None:
    configured = os.environ.get("SECRETS_DIR", _DEFAULT_SECRETS_DIR)
    return configured if Path(configured).is_dir() else None


# None when absent, because pydantic-settings warns on a missing directory.
_SECRETS_DIR: Final = _resolve_secrets_dir()


class DatabaseSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=_ENV_FILE, extra="ignore", secrets_dir=_SECRETS_DIR)

    host: str = Field(default="localhost", alias="POSTGRES_HOST")
    port: int = Field(default=5432, alias="POSTGRES_PORT")
    user: str = Field(default="monolith", alias="POSTGRES_USER")
    password: SecretStr = Field(default=SecretStr("monolith"), alias="POSTGRES_PASSWORD")
    db: str = Field(default="monolith", alias="POSTGRES_DB")
    sslmode: SslMode = Field(default="prefer", alias="POSTGRES_SSLMODE")
    migrator_user: str | None = Field(default=None, alias="POSTGRES_MIGRATOR_USER")
    migrator_password: SecretStr | None = Field(default=None, alias="POSTGRES_MIGRATOR_PASSWORD")
    connect_timeout_seconds: int = Field(default=5, alias="POSTGRES_CONNECT_TIMEOUT_SECONDS", gt=0)
    pool_timeout_seconds: float = Field(default=5.0, alias="POSTGRES_POOL_TIMEOUT_SECONDS", gt=0)

    @property
    def url(self) -> str:
        return self._url_for(self.user, self.password)

    @property
    def migrator_url(self) -> str:
        """DDL belongs to the schema owner; falls back to the runtime role when unset."""
        if self.migrator_user is None or self.migrator_password is None:
            return self.url
        return self._url_for(self.migrator_user, self.migrator_password)

    def _url_for(self, user: str, password: SecretStr) -> str:
        return (
            f"postgresql+psycopg://{quote(user, safe='')}"
            f":{quote(password.get_secret_value(), safe='')}"
            f"@{self.host}:{self.port}/{quote(self.db, safe='')}?sslmode={self.sslmode}"
        )


class RedisSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=_ENV_FILE, extra="ignore", secrets_dir=_SECRETS_DIR)

    host: str = Field(default="localhost", alias="REDIS_HOST")
    port: int = Field(default=6379, alias="REDIS_PORT")
    username: str | None = Field(default=None, alias="REDIS_USERNAME")
    password: SecretStr | None = Field(default=None, alias="REDIS_PASSWORD")
    db: int = Field(default=0, alias="REDIS_DB", ge=0)
    ssl: bool = Field(default=False, alias="REDIS_SSL")
    socket_timeout_seconds: float = Field(default=0.5, alias="REDIS_SOCKET_TIMEOUT_SECONDS", gt=0)
    connect_timeout_seconds: float = Field(default=1.0, alias="REDIS_CONNECT_TIMEOUT_SECONDS", gt=0)
    health_check_interval_seconds: int = Field(
        default=30, alias="REDIS_HEALTH_CHECK_INTERVAL_SECONDS", ge=0
    )

    @property
    def url(self) -> str:
        scheme = "rediss" if self.ssl else "redis"
        user = quote(self.username, safe="") if self.username else ""
        credentials = (
            f"{user}:{quote(self.password.get_secret_value(), safe='')}@" if self.password else ""
        )
        return f"{scheme}://{credentials}{self.host}:{self.port}/{self.db}"


class ThrottleSettings(BaseSettings):
    """Per-IP windows bound spray; the per-account counters bound stuffing against one address,
    once per source address and once, looser, across all of them. Backoff rather than lockout, so
    knowing an address cannot lock its owner out from the owner's own address."""

    model_config = SettingsConfigDict(env_file=_ENV_FILE, extra="ignore", secrets_dir=_SECRETS_DIR)

    # Generous, and generous on purpose: a pull is a primary-key read, the endpoint is on
    # somebody else's deploy path, and this limit exists to bound a spray rather than to
    # ration legitimate use.
    pull_per_ip: int = Field(default=120, alias="PULL_RATE_LIMIT_PER_IP", gt=0)
    pull_window_seconds: int = Field(default=60, alias="PULL_RATE_LIMIT_WINDOW_SECONDS", gt=0)
    validate_per_user: int = Field(default=60, alias="VALIDATE_RATE_LIMIT_PER_USER", gt=0)
    validate_window_seconds: int = Field(
        default=600, alias="VALIDATE_RATE_LIMIT_WINDOW_SECONDS", gt=0
    )
    publish_per_user: int = Field(default=30, alias="PUBLISH_RATE_LIMIT_PER_USER", gt=0)
    publish_window_seconds: int = Field(
        default=600, alias="PUBLISH_RATE_LIMIT_WINDOW_SECONDS", gt=0
    )
    login_per_ip: int = Field(default=20, alias="LOGIN_RATE_LIMIT_PER_IP", gt=0)
    login_window_seconds: int = Field(default=900, alias="LOGIN_RATE_LIMIT_WINDOW_SECONDS", gt=0)
    login_max_account_failures: int = Field(default=5, alias="LOGIN_MAX_ACCOUNT_FAILURES", gt=0)
    login_max_global_account_failures: int = Field(
        default=50, alias="LOGIN_MAX_GLOBAL_ACCOUNT_FAILURES", gt=0
    )
    login_backoff_base_seconds: int = Field(default=1, alias="LOGIN_BACKOFF_BASE_SECONDS", gt=0)
    login_backoff_max_seconds: int = Field(default=900, alias="LOGIN_BACKOFF_MAX_SECONDS", gt=0)
    register_per_ip: int = Field(default=5, alias="REGISTER_RATE_LIMIT_PER_IP", gt=0)
    register_window_seconds: int = Field(
        default=3600, alias="REGISTER_RATE_LIMIT_WINDOW_SECONDS", gt=0
    )
    refresh_per_ip: int = Field(default=60, alias="REFRESH_RATE_LIMIT_PER_IP", gt=0)
    email_probe_per_ip: int = Field(default=30, alias="EMAIL_PROBE_RATE_LIMIT_PER_IP", gt=0)
    email_probe_window_seconds: int = Field(
        default=900, alias="EMAIL_PROBE_RATE_LIMIT_WINDOW_SECONDS", gt=0
    )
    email_dispatch_per_ip: int = Field(default=10, alias="EMAIL_DISPATCH_RATE_LIMIT_PER_IP", gt=0)
    email_dispatch_window_seconds: int = Field(
        default=3600, alias="EMAIL_DISPATCH_RATE_LIMIT_WINDOW_SECONDS", gt=0
    )
    refresh_window_seconds: int = Field(
        default=900, alias="REFRESH_RATE_LIMIT_WINDOW_SECONDS", gt=0
    )
    catalog_per_ip: int = Field(default=120, alias="CATALOG_RATE_LIMIT_PER_IP", gt=0)
    catalog_window_seconds: int = Field(default=60, alias="CATALOG_RATE_LIMIT_WINDOW_SECONDS", gt=0)
    oauth_per_ip: int = Field(default=20, alias="OAUTH_RATE_LIMIT_PER_IP", gt=0)
    oauth_window_seconds: int = Field(default=900, alias="OAUTH_RATE_LIMIT_WINDOW_SECONDS", gt=0)
    handoff_per_user: int = Field(default=10, alias="HANDOFF_RATE_LIMIT_PER_USER", gt=0)
    handoff_window_seconds: int = Field(default=60, alias="HANDOFF_RATE_LIMIT_WINDOW_SECONDS", gt=0)

    @model_validator(mode="after")
    def _global_failure_cap_must_be_looser(self) -> Self:
        if self.login_max_global_account_failures < self.login_max_account_failures:
            raise ValueError(
                "LOGIN_MAX_GLOBAL_ACCOUNT_FAILURES must not be below LOGIN_MAX_ACCOUNT_FAILURES: "
                "the per-address block is what is meant to trip first."
            )
        return self

    @model_validator(mode="after")
    def _backoff_must_not_exceed_its_cap(self) -> Self:
        if self.login_backoff_base_seconds > self.login_backoff_max_seconds:
            raise ValueError(
                "LOGIN_BACKOFF_BASE_SECONDS must not exceed LOGIN_BACKOFF_MAX_SECONDS, "
                "or the very first penalty would already be capped and backoff would be "
                "a fixed delay rather than progressive."
            )
        return self


class EmailSettings(BaseSettings):
    """The console backend is the default so a local run never tries to reach an SMTP
    server. It logs whole messages, reset links and sign-in codes included, so `Settings`
    refuses it when `APP_ENV=production`."""

    model_config = SettingsConfigDict(env_file=_ENV_FILE, extra="ignore", secrets_dir=_SECRETS_DIR)

    backend: Literal["console", "smtp"] = Field(default="console", alias="EMAIL_BACKEND")
    sender: str = Field(default="no-reply@localhost", alias="EMAIL_FROM")
    smtp_host: str = Field(default="localhost", alias="SMTP_HOST")
    smtp_port: int = Field(default=587, alias="SMTP_PORT", gt=0, le=65535)
    smtp_user: str | None = Field(default=None, alias="SMTP_USER")
    smtp_password: SecretStr | None = Field(default=None, alias="SMTP_PASSWORD")
    smtp_starttls: bool = Field(default=True, alias="SMTP_STARTTLS")
    smtp_timeout_seconds: int = Field(default=10, alias="SMTP_TIMEOUT_SECONDS", gt=0)
    # Links in outgoing mail. Configured rather than taken from the request Host, which a
    # client controls: a forged Host would send the user a link to someone else's site.
    public_base_url: str = Field(default="http://localhost:8000", alias="PUBLIC_BASE_URL")

    @field_validator("public_base_url", mode="after")
    @classmethod
    def _strip_trailing_slash(cls, value: str) -> str:
        return value.rstrip("/")

    def require_smtp_credentials(self) -> tuple[str, SecretStr]:
        """Checked where the SMTP sender is built, so a service that never sends mail does not
        need the password mounted."""
        if self.smtp_user is None or self.smtp_password is None:
            raise ValueError(
                "EMAIL_BACKEND=smtp requires SMTP_USER and SMTP_PASSWORD: without them the "
                "app would start and then fail to deliver every verification and reset mail."
            )
        return self.smtp_user, self.smtp_password


class TokenTtlSettings(BaseSettings):
    """One-time links. Verification lasts a day because people read mail late; a reset lasts
    an hour because it is the stronger credential of the two."""

    model_config = SettingsConfigDict(env_file=_ENV_FILE, extra="ignore", secrets_dir=_SECRETS_DIR)

    email_verification_seconds: int = Field(
        default=86_400, alias="EMAIL_VERIFICATION_TTL_SECONDS", gt=0
    )
    password_reset_seconds: int = Field(default=3_600, alias="PASSWORD_RESET_TTL_SECONDS", gt=0)
    reactivation_seconds: int = Field(default=86_400, alias="REACTIVATION_TTL_SECONDS", gt=0)
    grace_period_days: int = Field(default=30, alias="ACCOUNT_GRACE_PERIOD_DAYS", gt=0)
    send_cooldown_seconds: int = Field(default=900, alias="EMAIL_SEND_COOLDOWN_SECONDS", gt=0)
    # The handle of the account a departing user's playbooks are reassigned to. Configurable
    # rather than hardcoded because it has to match what the migration seeded, and looked up
    # by name rather than id because the id is not stable across environments.
    ghost_username: str = Field(default="ghost", alias="GHOST_USERNAME", min_length=1)


class LoginCodeSettings(BaseSettings):
    """Emailed sign-in codes. Six digits is only ~20 bits, so the attempt budget is what bounds
    guessing, not the length: five tries against a million values is a 1-in-200 000 chance per
    code. The resend cooldown is a minute where a link's is fifteen, because a code that did
    not arrive has to be asked for again."""

    model_config = SettingsConfigDict(env_file=_ENV_FILE, extra="ignore", secrets_dir=_SECRETS_DIR)

    ttl_seconds: int = Field(default=600, alias="LOGIN_CODE_TTL_SECONDS", gt=0)
    max_attempts: int = Field(default=5, alias="LOGIN_CODE_MAX_ATTEMPTS", gt=0, le=20)
    resend_cooldown_seconds: int = Field(
        default=60, alias="LOGIN_CODE_RESEND_COOLDOWN_SECONDS", gt=0
    )
    # Across every code of one account: re-issuing a code every minute would otherwise hand a
    # guesser a fresh five tries each time. Past this, only a password or a provider gets in.
    max_failures_per_account: int = Field(default=20, alias="LOGIN_CODE_MAX_FAILURES", gt=0)
    failure_window_seconds: int = Field(
        default=86400, alias="LOGIN_CODE_FAILURE_WINDOW_SECONDS", gt=0
    )


class SecuritySettings(BaseSettings):
    """A signing key has no default: the process that issues tokens refuses to start without
    one (`require_keyring`), and no process falls back to a built-in key."""

    model_config = SettingsConfigDict(env_file=_ENV_FILE, extra="ignore", secrets_dir=_SECRETS_DIR)

    jwt_secret_key: SecretStr | None = Field(
        default=None, alias="JWT_SECRET_KEY", min_length=MIN_SIGNING_KEY_LENGTH
    )
    # "kid:secret,kid:secret". Verification accepts every entry while signing uses one, so a
    # key can be retired one refresh lifetime after it stops being active.
    jwt_keys: SecretStr | None = Field(default=None, alias="JWT_KEYS")
    jwt_active_kid: str | None = Field(default=None, alias="JWT_ACTIVE_KID")
    jwt_algorithm: Literal["HS256"] = Field(default="HS256", alias="JWT_ALGORITHM")
    access_token_ttl_seconds: int = Field(default=900, alias="ACCESS_TOKEN_TTL_SECONDS", gt=0)
    refresh_token_ttl_seconds: int = Field(
        default=2_592_000, alias="REFRESH_TOKEN_TTL_SECONDS", gt=0
    )
    bcrypt_rounds: int = Field(default=12, alias="BCRYPT_ROUNDS", ge=4, le=31)

    @property
    def keyring(self) -> dict[str, str]:
        """Every key a token may be verified against, by kid."""
        keys: dict[str, str] = {}
        if self.jwt_keys is not None:
            for entry in self.jwt_keys.get_secret_value().split(","):
                if not entry.strip():
                    continue
                kid, separator, secret = entry.strip().partition(":")
                if not separator:
                    raise ValueError(f"JWT_KEYS entry {kid!r} must be written as kid:secret.")
                keys[kid.strip()] = secret.strip()
        if self.jwt_secret_key is not None:
            keys.setdefault(DEFAULT_KID, self.jwt_secret_key.get_secret_value())
        return keys

    @property
    def active_kid(self) -> str:
        """The key tokens are signed with. Defaults to the first configured entry, so adding
        a key to the ring never silently changes which one signs."""
        if self.jwt_active_kid is not None:
            return self.jwt_active_kid
        return next(iter(self.keyring), DEFAULT_KID)

    def require_keyring(self) -> dict[str, str]:
        """The keyring, or a refusal to build anything that signs. Checked where the token
        service is built, not when settings load: only the process that issues tokens holds
        the key, and a process that never signs must not need it to start."""
        keys = self.keyring
        if not keys:
            raise ValueError(
                "JWT_SECRET_KEY or JWT_KEYS must be set. A default signing key committed to "
                "the source is not a secret: any environment that failed to inject the real "
                "one would boot happily and sign tokens anyone reading the repo could forge."
            )
        return keys

    @model_validator(mode="after")
    def _configured_keys_must_be_usable(self) -> Self:
        keys = self.keyring
        if not keys:
            return self
        for kid, secret in keys.items():
            if not _KID_PATTERN.match(kid):
                raise ValueError(
                    f"JWT_KEYS kid {kid!r} must be 1-32 characters of letters, digits, "
                    "underscores or hyphens: it travels in the token header."
                )
            if len(secret) < MIN_SIGNING_KEY_LENGTH:
                raise ValueError(
                    f"The signing key for kid {kid!r} is shorter than "
                    f"{MIN_SIGNING_KEY_LENGTH} characters."
                )
        if self.active_kid not in keys:
            raise ValueError(
                f"JWT_ACTIVE_KID {self.active_kid!r} is not in the keyring, so nothing could "
                "sign a token."
            )
        return self

    @model_validator(mode="after")
    def _access_must_expire_before_refresh(self) -> Self:
        if self.access_token_ttl_seconds >= self.refresh_token_ttl_seconds:
            raise ValueError(
                "ACCESS_TOKEN_TTL_SECONDS must be shorter than "
                "REFRESH_TOKEN_TTL_SECONDS; a short-lived access token is the only "
                "thing bounding a session between refreshes."
            )
        return self


class CookieSettings(BaseSettings):
    """Defaults assume a same-site frontend, where SameSite=Strict alone defeats CSRF."""

    model_config = SettingsConfigDict(env_file=_ENV_FILE, extra="ignore", secrets_dir=_SECRETS_DIR)

    name: str = Field(default="refresh_token", alias="REFRESH_COOKIE_NAME", min_length=1)
    secure: bool = Field(default=True, alias="REFRESH_COOKIE_SECURE")
    samesite: Literal["strict", "lax", "none"] = Field(
        default="strict", alias="REFRESH_COOKIE_SAMESITE"
    )
    domain: str | None = Field(default=None, alias="REFRESH_COOKIE_DOMAIN")
    path: str = Field(default="/api/v1/auth", alias="REFRESH_COOKIE_PATH")

    @field_validator("domain", mode="after")
    @classmethod
    def _blank_domain_means_unset(cls, value: str | None) -> str | None:
        """An empty Domain attribute is not the same as omitting it, which scopes to the host."""
        if value is None or not value.strip():
            return None
        return value.strip()

    @model_validator(mode="after")
    def _samesite_none_requires_secure(self) -> Self:
        if self.samesite == "none" and not self.secure:
            raise ValueError(
                "REFRESH_COOKIE_SAMESITE=none requires REFRESH_COOKIE_SECURE=true: "
                "browsers reject a SameSite=None cookie that is not Secure, which "
                "would silently drop the refresh cookie."
            )
        return self


class PlatformSettings(BaseSettings):
    """Every default here fails loudly when wrong rather than quietly exposing something."""

    model_config = SettingsConfigDict(env_file=_ENV_FILE, extra="ignore", secrets_dir=_SECRETS_DIR)

    # NoDecode, or pydantic-settings JSON-parses the value before any validator runs.
    allowed_hosts: Annotated[tuple[str, ...], NoDecode] = Field(
        default=("localhost", "127.0.0.1"), alias="ALLOWED_HOSTS"
    )
    # Credentialed CORS forbids a wildcard, so browser origins are an explicit list.
    allowed_origins: Annotated[tuple[str, ...], NoDecode] = Field(
        default=("http://localhost:3000",), alias="CORS_ALLOWED_ORIGINS"
    )
    # "production" turns on the refusals that a local run must not trip over, such as logging
    # mail to the console. The production overlay sets it on every service.
    environment: Literal["development", "production"] = Field(
        default="development", alias="APP_ENV"
    )
    enable_api_docs: bool = Field(default=False, alias="ENABLE_API_DOCS")
    enable_hsts: bool = Field(default=True, alias="ENABLE_HSTS")
    max_request_bytes: int = Field(default=1_048_576, alias="MAX_REQUEST_BYTES", gt=0)
    pull_cache_bytes: int = Field(default=64 * 1024 * 1024, alias="PULL_CACHE_BYTES", ge=0)
    otel_endpoint: str | None = Field(default=None, alias="OTEL_EXPORTER_OTLP_ENDPOINT")
    trusted_proxy_hops: int = Field(default=0, alias="TRUSTED_PROXY_HOPS", ge=0)
    # NOTIFICATIONS_SPEC N7: webhooks to loopback, private and link-local addresses, and over
    # plain http, are refused. Local development against a receiver on this machine only.
    webhook_allow_private: bool = Field(default=False, alias="WEBHOOK_ALLOW_PRIVATE")
    # VULNERABILITIES_SPEC V3: where `scan-packages` asks; only distribution, package and
    # version are ever sent.
    vulnerability_database_url: str = Field(
        default="https://api.osv.dev", alias="VULNERABILITY_DATABASE_URL"
    )
    # WEB_SEARCH_SPEC W3: unset or empty leaves the assistant's web search off.
    web_search_api_key: SecretStr | None = Field(default=None, alias="WEB_SEARCH_API_KEY")
    web_search_url: str = Field(default="https://api.tavily.com/search", alias="WEB_SEARCH_URL")
    # AUTH_HARDENING D27: where `POST /auth/handoff` sends the browser. Unset, the handoff
    # answers 503 console_unavailable.
    console_base_url: str | None = Field(default=None, alias="CONSOLE_BASE_URL")

    @field_validator("console_base_url", mode="after")
    @classmethod
    def _console_must_be_a_bare_origin(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        origin = value.strip()
        parsed = urlparse(origin)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.path:
            raise ValueError(
                f"CONSOLE_BASE_URL {origin!r} is not a bare origin. Expected "
                "scheme://host[:port], with no trailing slash or path."
            )
        if parsed.params or parsed.query or parsed.fragment:
            raise ValueError(f"CONSOLE_BASE_URL {origin!r} must carry no query or fragment.")
        return origin

    @field_validator("allowed_hosts", "allowed_origins", mode="before")
    @classmethod
    def _split_comma_separated(cls, value: object) -> object:
        if isinstance(value, str):
            return tuple(part.strip() for part in value.split(",") if part.strip())
        return value

    @field_validator("allowed_origins", mode="after")
    @classmethod
    def _origins_must_be_bare(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for origin in value:
            if origin == "*":
                raise ValueError(
                    "CORS_ALLOWED_ORIGINS cannot contain '*': a browser discards a "
                    "credentialed response carrying a wildcard, so the refresh cookie "
                    "would silently never arrive."
                )
            parsed = urlparse(origin)
            if not parsed.scheme or not parsed.netloc or parsed.path:
                raise ValueError(
                    f"{origin!r} is not a bare origin. Expected scheme://host[:port], "
                    "with no trailing slash or path, because that is what a browser sends."
                )
        return value

    @model_validator(mode="after")
    def _allowed_hosts_must_not_be_empty(self) -> Self:
        if not self.allowed_hosts:
            raise ValueError(
                "ALLOWED_HOSTS must list at least one host: an empty list would reject "
                "every request, and defaulting to '*' would disable Host validation."
            )
        return self

    @model_validator(mode="after")
    def _console_must_be_allowed_to_call(self) -> Self:
        if self.console_base_url is not None and self.console_base_url not in self.allowed_origins:
            raise ValueError(
                "CONSOLE_BASE_URL must also be listed in CORS_ALLOWED_ORIGINS: Console calls "
                "the API with the refresh cookie, and a browser drops a credentialed response "
                "from an origin the API does not allow."
            )
        return self


class GenerationSettings(BaseSettings):
    """Disabled unless configured (`GENERATION_SPEC.md` D9): a deployment that forgot its key must
    say so rather than quietly serve the offline generator's output as if a model wrote it."""

    model_config = SettingsConfigDict(env_file=_ENV_FILE, extra="ignore", secrets_dir=_SECRETS_DIR)

    provider: Literal["disabled", "fake", "openai"] = Field(
        default="disabled", alias="GENERATION_PROVIDER"
    )
    api_key: SecretStr | None = Field(default=None, alias="GENERATION_API_KEY")
    base_url: str | None = Field(default=None, alias="GENERATION_BASE_URL")
    model: str = Field(default="gpt-4o-mini", alias="GENERATION_MODEL", min_length=1)
    timeout_seconds: int = Field(default=30, alias="GENERATION_TIMEOUT_SECONDS", gt=0, le=300)
    daily_limit: int = Field(default=30, alias="GENERATION_DAILY_LIMIT", gt=0)
    analysis_daily_limit: int = Field(default=50, alias="ANALYSIS_DAILY_LIMIT", gt=0)

    @field_validator("base_url", mode="after")
    @classmethod
    def _blank_base_url_means_unset(cls, value: str | None) -> str | None:
        return value.strip() or None if value is not None else None

    @field_validator("api_key", mode="after")
    @classmethod
    def _key_without_its_newline(cls, value: SecretStr | None) -> SecretStr | None:
        """A key written to its secret file with `echo` ends in a newline, which would otherwise
        travel into the `Authorization` header and fail every call."""
        if value is None:
            return None
        key = value.get_secret_value().strip()
        return SecretStr(key) if key else None

    @model_validator(mode="after")
    def _a_provider_needs_its_key(self) -> Self:
        if self.provider == "openai" and (
            self.api_key is None or not self.api_key.get_secret_value().strip()
        ):
            raise ValueError(
                "GENERATION_PROVIDER=openai requires GENERATION_API_KEY: without it every "
                "generation would fail at the provider instead of at startup."
            )
        return self


def _hex_key(value: SecretStr | None, name: str, what: str) -> SecretStr | None:
    """Blank is unset; anything else must be 64 hex characters, as `make secrets` writes it."""
    if value is None or not value.get_secret_value().strip():
        return None
    key = value.get_secret_value().strip()
    if len(key) != HEX_KEY_LENGTH or any(c not in hexdigits for c in key):
        raise ValueError(f"{name} must be 64 hex characters ({what}), as `make secrets` writes it.")
    return SecretStr(key.lower())


class SigningSettings(BaseSettings):
    """`SIGNED_SCRIPTS_SPEC.md` S1: off when unset, fatal when malformed - a key that is present but
    unusable must not quietly turn signing off."""

    model_config = SettingsConfigDict(env_file=_ENV_FILE, extra="ignore", secrets_dir=_SECRETS_DIR)

    key: SecretStr | None = Field(default=None, alias="SIGNING_KEY")

    @field_validator("key", mode="after")
    @classmethod
    def _a_key_is_a_seed(cls, value: SecretStr | None) -> SecretStr | None:
        return _hex_key(value, "SIGNING_KEY", "a 32-byte Ed25519 seed")


class CliReleaseSettings(BaseSettings):
    """ONBOARDING_PLAN O0b: the CLI release `GET /install.sh` installs and the API origin the agent
    it installs talks to. Unset (any of the four), the installer answers `404 # not configured`;
    set, each must be well formed, because a checksum that is present but wrong would refuse every
    install. The origin is configured, never taken from a request's `Host`."""

    model_config = SettingsConfigDict(env_file=_ENV_FILE, extra="ignore", secrets_dir=_SECRETS_DIR)

    version: str | None = Field(default=None, alias="CLI_VERSION")
    sha256_linux_amd64: str | None = Field(default=None, alias="CLI_SHA256_LINUX_AMD64")
    sha256_linux_arm64: str | None = Field(default=None, alias="CLI_SHA256_LINUX_ARM64")
    public_api_origin: str | None = Field(default=None, alias="PUBLIC_API_ORIGIN")
    releases_url: str = Field(
        default="https://github.com/script-sh/cli/releases/download", alias="CLI_RELEASES_URL"
    )

    @field_validator(
        "version", "sha256_linux_amd64", "sha256_linux_arm64", "public_api_origin", mode="before"
    )
    @classmethod
    def _blank_is_unset(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value.strip() if isinstance(value, str) else value

    @field_validator("version", mode="after")
    @classmethod
    def _a_version_without_v(cls, value: str | None) -> str | None:
        version = None if value is None else value.removeprefix("v")
        if version is not None and not re.fullmatch(
            r"[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.-]{1,40})?", version
        ):
            raise ValueError("CLI_VERSION must be a release version such as 1.2.3.")
        return version

    @field_validator("sha256_linux_amd64", "sha256_linux_arm64", mode="after")
    @classmethod
    def _a_sha256(cls, value: str | None) -> str | None:
        if value is not None and not re.fullmatch(r"[0-9a-fA-F]{64}", value):
            raise ValueError("CLI_SHA256_LINUX_* must be 64 hex characters, as sha256sum prints.")
        return None if value is None else value.lower()

    @field_validator("public_api_origin", mode="after")
    @classmethod
    def _an_https_origin(cls, value: str | None) -> str | None:
        origin = None if value is None else value.rstrip("/")
        if origin is not None and not re.fullmatch(
            r"https://[A-Za-z0-9.-]{1,253}(?::[0-9]{1,5})?", origin
        ):
            raise ValueError(
                "PUBLIC_API_ORIGIN must be the API's bare https origin, such as "
                "https://api.example.com: the installed agent sends the machine token there."
            )
        return origin

    @field_validator("releases_url", mode="after")
    @classmethod
    def _an_https_url(cls, value: str) -> str:
        url = value.rstrip("/")
        if not re.fullmatch(
            r"(?:https://[A-Za-z0-9.-]+|http://(?:127\.0\.0\.1|localhost))(?::[0-9]{1,5})?"
            r"(?:/[A-Za-z0-9._~-]+)*",
            url,
        ):
            raise ValueError(
                "CLI_RELEASES_URL must be an https URL with a plain path "
                "(plain http only for 127.0.0.1 or localhost)."
            )
        return url


class MfaSettings(BaseSettings):
    """`MFA_SPEC.md` M2: the key TOTP secrets are sealed with. Off when unset, fatal when
    malformed."""

    model_config = SettingsConfigDict(env_file=_ENV_FILE, extra="ignore", secrets_dir=_SECRETS_DIR)

    key: SecretStr | None = Field(default=None, alias="MFA_KEY")

    @field_validator("key", mode="after")
    @classmethod
    def _a_key_is_32_bytes(cls, value: SecretStr | None) -> SecretStr | None:
        return _hex_key(value, "MFA_KEY", "a 32-byte AES-256 key")


class AssistantKeySettings(BaseSettings):
    """`ASSISTANT1_SPEC.md` A4: the key the assistant operator's `ssok_` key is sealed under.
    Unset, chat creation answers `503 assistant_unavailable`; malformed, startup fails."""

    model_config = SettingsConfigDict(env_file=_ENV_FILE, extra="ignore", secrets_dir=_SECRETS_DIR)

    key: SecretStr | None = Field(default=None, alias="ASSISTANT_KEY")

    @field_validator("key", mode="after")
    @classmethod
    def _a_key_is_32_bytes(cls, value: SecretStr | None) -> SecretStr | None:
        return _hex_key(value, "ASSISTANT_KEY", "a 32-byte AES-256 key")


_TRACING_SWITCHES: Final = (
    "LANGSMITH_TRACING",
    "LANGSMITH_TRACING_V2",
    "LANGCHAIN_TRACING",
    "LANGCHAIN_TRACING_V2",
)


def _truthy(value: str | None) -> bool:
    return value is not None and value.strip().lower() not in {"", "0", "false", "no", "off"}


class AiSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=_ENV_FILE, extra="ignore", secrets_dir=_SECRETS_DIR)

    provider_key: SecretStr | None = Field(default=None, alias="PROVIDER_KEY")
    platform_fallback: bool = Field(default=True, alias="PLATFORM_AI_FALLBACK")
    platform_fallback_agent: bool = Field(default=True, alias="PLATFORM_AI_FALLBACK_AGENT")
    platform_agent_effort: bool = Field(default=False, alias="PLATFORM_AGENT_EFFORT")
    platform_transcribe_provider: Literal["disabled", "fake", "openrouter"] = Field(
        default="disabled", alias="PLATFORM_TRANSCRIBE_PROVIDER"
    )
    platform_transcribe_model: str = Field(
        default="elevenlabs/scribe-v2", alias="PLATFORM_TRANSCRIBE_MODEL", min_length=1
    )
    platform_transcribe_usd_per_minute: Decimal = Field(
        default=Decimal("0.005"), alias="PLATFORM_TRANSCRIBE_USD_PER_MINUTE", gt=0, le=100
    )
    min_reserve_usd: Decimal = Field(
        default=Decimal("0.05"), alias="AI_MIN_RESERVE_USD", gt=0, le=100
    )
    platform_input_usd_per_mtok: Decimal | None = Field(
        default=None, alias="PLATFORM_AI_INPUT_USD_PER_MTOK", ge=0, le=100_000
    )
    platform_output_usd_per_mtok: Decimal | None = Field(
        default=None, alias="PLATFORM_AI_OUTPUT_USD_PER_MTOK", ge=0, le=100_000
    )

    @field_validator("provider_key", mode="after")
    @classmethod
    def _a_key_is_32_bytes(cls, value: SecretStr | None) -> SecretStr | None:
        return _hex_key(value, "PROVIDER_KEY", "a 32-byte AES-256 key")

    @field_validator("platform_input_usd_per_mtok", "platform_output_usd_per_mtok", mode="before")
    @classmethod
    def _blank_price_means_unset(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @model_validator(mode="after")
    def _no_unmasked_tracing(self) -> Self:
        switched = [name for name in _TRACING_SWITCHES if _truthy(os.environ.get(name))]
        if switched:
            raise ValueError(
                f"{', '.join(switched)} must be off: LangSmith tracing is not supported yet "
                "(docs/AI_PROVIDERS_SPEC.md AP34)."
            )
        return self


class AssistantSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=_ENV_FILE, extra="ignore", secrets_dir=_SECRETS_DIR)

    session_usd: Decimal = Field(default=Decimal(1), alias="ASSISTANT_SESSION_USD", gt=0, le=1000)
    session_tokens: int = Field(default=500_000, alias="ASSISTANT_SESSION_TOKENS", gt=0)
    messages_per_minute: int = Field(default=20, alias="ASSISTANT_MESSAGES_PER_MINUTE", gt=0)
    stream_seconds: float = Field(default=300, alias="ASSISTANT_STREAM_SECONDS", gt=0)
    streams_per_person: int = Field(default=6, alias="ASSISTANT_STREAMS_PER_PERSON", ge=1, le=100)
    daily_limit_usd: Decimal = Field(
        default=Decimal("0.50"), alias="ASSISTANT_DAILY_LIMIT_USD", ge=0, le=1000
    )
    dictation: bool = Field(default=True, alias="ASSISTANT_DICTATION")
    dictations_per_minute: int = Field(default=6, alias="ASSISTANT_DICTATIONS_PER_MINUTE", gt=0)
    dictation_concurrency: int = Field(
        default=2,
        alias="DICTATION_CONCURRENCY",
        ge=1,
        le=8,
        description=(
            "Dictations held per API process at once. Each holds at most 30 MiB (the reader's "
            "buffer, its bytes, the SDK's encoded body); 2 slots x 2 processes = 120 MiB beside "
            "two 64 MiB blob caches, of the api service's 768 MiB. Redo this sum before raising it."
        ),
    )
    dictation_upload_seconds: float = Field(
        default=30, alias="DICTATION_UPLOAD_SECONDS", ge=5, le=120
    )
    dictation_provider_timeout_seconds: float = Field(
        default=45, alias="DICTATION_PROVIDER_TIMEOUT_SECONDS", ge=5, le=120
    )


class OAuthSettings(BaseSettings):
    """`OAUTH_SPEC.md` O1: a provider is on when both halves of its app are set. Half of one is
    a startup failure of the API (`require_whole_apps`), not a button that cannot work."""

    model_config = SettingsConfigDict(env_file=_ENV_FILE, extra="ignore", secrets_dir=_SECRETS_DIR)

    github_client_id: str | None = Field(default=None, alias="GITHUB_CLIENT_ID")
    github_client_secret: SecretStr | None = Field(default=None, alias="GITHUB_CLIENT_SECRET")
    google_client_id: str | None = Field(default=None, alias="GOOGLE_CLIENT_ID")
    google_client_secret: SecretStr | None = Field(default=None, alias="GOOGLE_CLIENT_SECRET")

    @field_validator(
        "github_client_id",
        "github_client_secret",
        "google_client_id",
        "google_client_secret",
        mode="before",
    )
    @classmethod
    def _blank_means_unset(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    def require_whole_apps(self) -> None:
        """Checked where the identity providers are built, so a service that never signs anyone
        in does not need the secrets mounted."""
        for name, client_id, secret in (
            ("GITHUB", self.github_client_id, self.github_client_secret),
            ("GOOGLE", self.google_client_id, self.google_client_secret),
        ):
            if (client_id is None) != (secret is None):
                raise ValueError(f"{name}_CLIENT_ID and {name}_CLIENT_SECRET must be set together.")


class WorkerSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=_ENV_FILE, extra="ignore", secrets_dir=_SECRETS_DIR)

    concurrency: int = Field(default=4, alias="WORKER_CONCURRENCY", ge=1, le=64)
    poll_seconds: float = Field(default=5.0, alias="WORKER_POLL_SECONDS", gt=0)
    notifications_seconds: float = Field(default=15.0, alias="WORKER_NOTIFICATIONS_SECONDS", gt=0)
    shutdown_seconds: float = Field(default=30.0, alias="WORKER_SHUTDOWN_SECONDS", ge=0)
    health_file: str = Field(default="/tmp/worker-alive", alias="WORKER_HEALTH_FILE")


class McpSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=_ENV_FILE, extra="ignore", secrets_dir=_SECRETS_DIR)

    port: int = Field(default=8001, alias="MCP_PORT", ge=1, le=65535)
    workers: int = Field(default=2, alias="MCP_WORKERS", ge=1, le=32)
    requests_per_minute: int = Field(default=1200, alias="MCP_REQUESTS_PER_MINUTE", ge=1)
    allowed_hosts: Annotated[tuple[str, ...], NoDecode] = Field(
        default=("localhost:*", "127.0.0.1:*"), alias="MCP_ALLOWED_HOSTS"
    )
    allowed_origins: Annotated[tuple[str, ...], NoDecode] = Field(
        default=(), alias="MCP_ALLOWED_ORIGINS"
    )

    @field_validator("allowed_hosts", "allowed_origins", mode="before")
    @classmethod
    def _split_comma_separated(cls, value: object) -> object:
        if isinstance(value, str):
            return tuple(part.strip() for part in value.split(",") if part.strip())
        return value


class InsightSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=_ENV_FILE, extra="ignore", secrets_dir=_SECRETS_DIR)

    live: bool = Field(default=True, alias="MACHINE_INSIGHT_LIVE")
    inspect: bool = Field(default=True, alias="MACHINE_INSIGHT_INSPECT")
    actions: bool = Field(default=True, alias="MACHINE_INSIGHT_ACTIONS")
    updates: bool = Field(default=True, alias="MACHINE_INSIGHT_UPDATES")
    alerts: bool = Field(default=True, alias="MACHINE_INSIGHT_ALERTS")
    rollup_days: int = Field(default=30, alias="METRICS_ROLLUP_DAYS", ge=7, le=365)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=_ENV_FILE, extra="ignore", secrets_dir=_SECRETS_DIR)

    backend_port: int = Field(default=8000, alias="BACKEND_PORT")
    database: DatabaseSettings = Field(default_factory=DatabaseSettings)
    redis: RedisSettings = Field(default_factory=RedisSettings)
    security: SecuritySettings = Field(default_factory=SecuritySettings)
    cookies: CookieSettings = Field(default_factory=CookieSettings)
    platform: PlatformSettings = Field(default_factory=PlatformSettings)
    throttle: ThrottleSettings = Field(default_factory=ThrottleSettings)
    email: EmailSettings = Field(default_factory=EmailSettings)
    token_ttls: TokenTtlSettings = Field(default_factory=TokenTtlSettings)
    login_codes: LoginCodeSettings = Field(default_factory=LoginCodeSettings)
    generation: GenerationSettings = Field(default_factory=GenerationSettings)
    signing: SigningSettings = Field(default_factory=SigningSettings)
    cli_release: CliReleaseSettings = Field(default_factory=CliReleaseSettings)
    mfa: MfaSettings = Field(default_factory=MfaSettings)
    ai: AiSettings = Field(default_factory=AiSettings)
    assistant: AssistantSettings = Field(default_factory=AssistantSettings)
    assistant_sealing: AssistantKeySettings = Field(default_factory=AssistantKeySettings)
    oauth: OAuthSettings = Field(default_factory=OAuthSettings)
    worker: WorkerSettings = Field(default_factory=WorkerSettings)
    mcp: McpSettings = Field(default_factory=McpSettings)
    insight: InsightSettings = Field(default_factory=InsightSettings)

    @model_validator(mode="after")
    def _production_mail_is_not_logged(self) -> Self:
        if self.platform.environment == "production" and self.email.backend == "console":
            raise ValueError(
                "EMAIL_BACKEND=console is refused when APP_ENV=production: it writes whole "
                "messages, password-reset links and sign-in codes included, to the log. "
                "Set EMAIL_BACKEND=smtp."
            )
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Lazy so that importing this module has no side effect and needs no environment."""
    return Settings()
