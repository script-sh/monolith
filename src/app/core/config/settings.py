from functools import lru_cache
from typing import Literal, Self

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class DatabaseSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    host: str = Field(default="localhost", alias="POSTGRES_HOST")
    port: int = Field(default=5432, alias="POSTGRES_PORT")
    user: str = Field(default="monolith", alias="POSTGRES_USER")
    password: SecretStr = Field(default=SecretStr("monolith"), alias="POSTGRES_PASSWORD")
    db: str = Field(default="monolith", alias="POSTGRES_DB")

    @property
    def url(self) -> str:
        return (
            f"postgresql+psycopg://{self.user}:{self.password.get_secret_value()}"
            f"@{self.host}:{self.port}/{self.db}"
        )


class SecuritySettings(BaseSettings):
    """JWT_SECRET_KEY has no default: a missing secret must crash startup, not fall back."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    jwt_secret_key: SecretStr = Field(alias="JWT_SECRET_KEY", min_length=32)
    # Single-value literal: it forbids `none` while keeping the secret-length
    # requirement fixed, since HS384/HS512 want a longer key than min_length above.
    jwt_algorithm: Literal["HS256"] = Field(default="HS256", alias="JWT_ALGORITHM")
    access_token_ttl_seconds: int = Field(default=900, alias="ACCESS_TOKEN_TTL_SECONDS", gt=0)
    refresh_token_ttl_seconds: int = Field(
        default=2_592_000, alias="REFRESH_TOKEN_TTL_SECONDS", gt=0
    )
    bcrypt_rounds: int = Field(default=12, alias="BCRYPT_ROUNDS", ge=4, le=31)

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

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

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


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    backend_port: int = Field(default=8000, alias="BACKEND_PORT")
    database: DatabaseSettings = Field(default_factory=DatabaseSettings)
    security: SecuritySettings = Field(default_factory=SecuritySettings)
    cookies: CookieSettings = Field(default_factory=CookieSettings)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Lazy so that importing this module has no side effect and needs no environment."""
    return Settings()
