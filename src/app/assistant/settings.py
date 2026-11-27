from __future__ import annotations

import os
from pathlib import Path
from string import hexdigits
from typing import Final, Self
from urllib.parse import quote

from pydantic import AliasChoices, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_SECRETS_DIR: Final = "/run/secrets"
HEX_KEY_LENGTH: Final = 64
TRACING_SWITCHES: Final = (
    "LANGSMITH_TRACING",
    "LANGSMITH_TRACING_V2",
    "LANGCHAIN_TRACING",
    "LANGCHAIN_TRACING_V2",
)


def _secrets_dir() -> str | None:
    configured = os.environ.get("SECRETS_DIR", DEFAULT_SECRETS_DIR)
    return configured if Path(configured).is_dir() else None


def _truthy(value: str | None) -> bool:
    return value is not None and value.strip().lower() not in {"", "0", "false", "no", "off"}


class AssistantProcessSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", secrets_dir=_secrets_dir())

    host: str = Field(
        default="localhost",
        validation_alias=AliasChoices("ASSISTANT_DATABASE_HOST", "POSTGRES_HOST"),
    )
    port: int = Field(
        default=5432, validation_alias=AliasChoices("ASSISTANT_DATABASE_PORT", "POSTGRES_PORT")
    )
    database: str = Field(
        default="monolith", validation_alias=AliasChoices("ASSISTANT_DATABASE_NAME", "POSTGRES_DB")
    )
    sslmode: str = Field(
        default="prefer",
        validation_alias=AliasChoices("ASSISTANT_DATABASE_SSLMODE", "POSTGRES_SSLMODE"),
    )
    user: str = Field(default="monolith_assistant", alias="ASSISTANT_DATABASE_USER")
    password: SecretStr = Field(default=SecretStr("monolith"), alias="ASSISTANT_DATABASE_PASSWORD")
    owner_user: str | None = Field(default=None, alias="POSTGRES_MIGRATOR_USER")
    owner_password: SecretStr | None = Field(default=None, alias="POSTGRES_MIGRATOR_PASSWORD")
    app_role: str | None = Field(default=None, alias="POSTGRES_USER")
    pool_size: int = Field(default=4, alias="ASSISTANT_POOL_SIZE", ge=1, le=16)
    pool_overflow: int = Field(default=2, alias="ASSISTANT_POOL_OVERFLOW", ge=0, le=8)

    key: SecretStr | None = Field(default=None, alias="ASSISTANT_KEY")

    mcp_url: str = Field(default="http://mcp:8001", alias="MCP_INTERNAL_URL")
    model_timeout_seconds: float = Field(default=180, alias="ASSISTANT_MODEL_TIMEOUT_SECONDS", gt=0)
    tool_timeout_seconds: float = Field(default=120, alias="ASSISTANT_TOOL_TIMEOUT_SECONDS", gt=0)

    redis_host: str = Field(default="localhost", alias="REDIS_HOST")
    redis_port: int = Field(default=6379, alias="REDIS_PORT")
    redis_user: str = Field(default="assistant", alias="REDIS_ASSISTANT_USER")
    redis_password: SecretStr | None = Field(default=None, alias="REDIS_ASSISTANT_PASSWORD")

    concurrency: int = Field(default=4, alias="ASSISTANT_CONCURRENCY", ge=1, le=64)
    turns_per_person: int = Field(default=1, alias="ASSISTANT_TURNS_PER_PERSON", ge=1, le=16)
    hops_per_turn: int = Field(default=4, alias="ASSISTANT_HOPS_PER_TURN", ge=1, le=32)
    tool_calls_per_turn: int = Field(default=40, alias="ASSISTANT_TOOL_CALLS_PER_TURN", ge=1)
    turn_seconds: float = Field(default=300, alias="ASSISTANT_TURN_SECONDS", gt=0)
    context_chars: int = Field(default=120_000, alias="ASSISTANT_CONTEXT_CHARS", ge=1000)
    recursion_limit: int = Field(default=200, alias="ASSISTANT_RECURSION_LIMIT", ge=10)
    lease_seconds: int = Field(default=120, alias="ASSISTANT_LEASE_SECONDS", ge=5)
    lease_extend_seconds: float = Field(default=30, alias="ASSISTANT_LEASE_EXTEND_SECONDS", gt=0)
    poll_seconds: float = Field(default=10, alias="ASSISTANT_POLL_SECONDS", gt=0)
    retention_days: int = Field(default=90, alias="ASSISTANT_RETENTION_DAYS", ge=1)
    retention_seconds: float = Field(default=3600, alias="ASSISTANT_RETENTION_SECONDS", gt=0)
    health_port: int = Field(default=8002, alias="ASSISTANT_HEALTH_PORT", ge=1, le=65535)

    @field_validator("key", mode="after")
    @classmethod
    def _a_key_is_32_bytes(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None or not value.get_secret_value().strip():
            return None
        key = value.get_secret_value().strip()
        if len(key) != HEX_KEY_LENGTH or any(c not in hexdigits for c in key):
            raise ValueError(
                "ASSISTANT_KEY must be 64 hex characters, as `make secrets` writes it."
            )
        return SecretStr(key.lower())

    @model_validator(mode="after")
    def _no_unmasked_tracing(self) -> Self:
        switched = [name for name in TRACING_SWITCHES if _truthy(os.environ.get(name))]
        if switched:
            raise ValueError(
                f"{', '.join(switched)} must be off: LangSmith tracing is not supported."
            )
        return self

    def conninfo(self, *, owner: bool = False) -> str:
        user = self.owner_user if owner else self.user
        password = self.owner_password if owner else self.password
        if user is None or password is None:
            raise ValueError("POSTGRES_MIGRATOR_USER and POSTGRES_MIGRATOR_PASSWORD are required.")
        return (
            f"postgresql://{quote(user, safe='')}:{quote(password.get_secret_value(), safe='')}"
            f"@{self.host}:{self.port}/{quote(self.database, safe='')}?sslmode={self.sslmode}"
        )

    @property
    def redis_url(self) -> str:
        password = "" if self.redis_password is None else self.redis_password.get_secret_value()
        credentials = f"{quote(self.redis_user, safe='')}:{quote(password, safe='')}@"
        return f"redis://{credentials}{self.redis_host}:{self.redis_port}/0"
