"""Shared database fixtures, session-scoped and lazy so a unit-only run starts no container."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from alembic import command
from alembic.config import Config
from pydantic import SecretStr
from sqlalchemy import text
from testcontainers.postgres import PostgresContainer
from testcontainers.redis import RedisContainer

from src.app.core.config.settings import (
    AssistantKeySettings,
    DatabaseSettings,
    RedisSettings,
    Settings,
    SigningSettings,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy import Connection

REPO_ROOT = Path(__file__).resolve().parents[1]
TEST_SECRET = SecretStr("t" * 32)
TEST_ASSISTANT_KEY = "a1" * 32
TEST_SIGNING_SEED = "11" * 32


def alembic_config(url: str) -> Config:
    """Both paths are absolute because alembic.ini resolves script_location against the cwd."""
    config = Config(str(REPO_ROOT / "alembic.ini"))
    config.set_main_option(
        "script_location", str(REPO_ROOT / "src/app/infrastructure/persistence/migrations")
    )
    config.set_main_option("sqlalchemy.url", url)
    return config


def settings_for(
    url: str,
    *,
    secure_cookies: bool = True,
    redis_host: str = "localhost",
    redis_port: int = 6379,
) -> Settings:
    """Rebuilt from the container URL, since testcontainers picks a random host port."""
    _, _, credentials_and_host = url.partition("://")
    credentials, _, host_and_db = credentials_and_host.partition("@")
    user, _, password = credentials.partition(":")
    host_port, _, database = host_and_db.partition("/")
    host, _, port = host_port.partition(":")
    return Settings(
        _env_file=None,
        JWT_SECRET_KEY=TEST_SECRET,
        BCRYPT_ROUNDS=4,
        REFRESH_COOKIE_SECURE=secure_cookies,
        database=DatabaseSettings(
            _env_file=None,
            POSTGRES_HOST=host,
            POSTGRES_PORT=int(port),
            POSTGRES_USER=user,
            POSTGRES_PASSWORD=SecretStr(password),
            POSTGRES_DB=database,
        ),
        redis=RedisSettings(_env_file=None, REDIS_HOST=redis_host, REDIS_PORT=redis_port),
        assistant_sealing=AssistantKeySettings(
            _env_file=None, ASSISTANT_KEY=SecretStr(TEST_ASSISTANT_KEY)
        ),
        signing=SigningSettings(_env_file=None, SIGNING_KEY=SecretStr(TEST_SIGNING_SEED)),
    )


@pytest.fixture(scope="session")
def postgres_url() -> Iterator[str]:
    with PostgresContainer("postgres:17-alpine", driver="psycopg") as container:
        yield container.get_connection_url()


@pytest.fixture(scope="session")
def migrated_url(postgres_url: str) -> str:
    command.upgrade(alembic_config(postgres_url), "head")
    return postgres_url


@pytest.fixture(scope="session")
def redis_endpoint() -> Iterator[tuple[str, int]]:
    with RedisContainer("redis:8-alpine") as container:
        yield container.get_container_host_ip(), int(container.get_exposed_port(6379))


GHOST_USERNAME = "ghost"
GHOST_EMAIL = "ghost@ghost.invalid"


def seed_system_rows(connection: Connection) -> None:
    """Restores what a TRUNCATE of `users` destroys.

    The migration seeds a ghost account that departing users' playbooks are reassigned to,
    and every fixture that truncates `users RESTART IDENTITY CASCADE` deletes it. Without it
    the purge job aborts by design, so a fixture that forgets this turns every purge test
    into a failure with no obvious connection to the truncate that caused it.

    It is inserted rather than preserved, and looked up by username rather than id, because
    RESTART IDENTITY means the ghost's id differs between one test and the next.
    """
    connection.execute(
        text(
            "INSERT INTO users (email, username, password_hash, email_verified_at, "
            "username_claimed_at, confusable_skeleton, created_at, updated_at, deleted_at) "
            "VALUES (:email, :username, NULL, NULL, now(), :username, now(), now(), NULL) "
            "ON CONFLICT DO NOTHING"
        ),
        {"email": GHOST_EMAIL, "username": GHOST_USERNAME},
    )
    # The truncate cascades into workspaces through the members' foreign key only, so the
    # ghost's personal workspace is restored by hand, as the migration made it.
    connection.execute(
        text(
            "INSERT INTO workspaces (id, kind, name, personal_owner_id) "
            "SELECT gen_random_uuid(), 'personal', 'Personal', id FROM users "
            "WHERE username = :username ON CONFLICT DO NOTHING"
        ),
        {"username": GHOST_USERNAME},
    )
    connection.execute(
        text(
            "INSERT INTO workspace_members (workspace_id, user_id, role) "
            "SELECT w.id, w.personal_owner_id, 'owner' FROM workspaces w "
            "JOIN users u ON u.id = w.personal_owner_id WHERE u.username = :username "
            "ON CONFLICT DO NOTHING"
        ),
        {"username": GHOST_USERNAME},
    )
