from __future__ import annotations

import time
from pathlib import Path
from typing import TYPE_CHECKING

import psycopg
import pytest
from alembic import command
from psycopg import errors
from testcontainers.core.container import DockerContainer
from testcontainers.core.wait_strategies import LogMessageWaitStrategy

from tests.conftest import alembic_config

if TYPE_CHECKING:
    from collections.abc import Iterator

pytestmark = pytest.mark.integration

INIT = Path(__file__).resolve().parents[2] / "docker" / "postgres-init"
OWNER = "monolith_migrator"
APP = "monolith_app"
ROLE = "monolith_assistant"


@pytest.fixture(scope="module")
def fresh_database(
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[tuple[DockerContainer, int]]:
    secrets = tmp_path_factory.mktemp("db-secrets")
    secrets.chmod(0o755)
    for name in ("postgres_password", "postgres_app_password", "postgres_assistant_password"):
        (secrets / name).write_text(f"{name}-0123456789")
    container = (
        DockerContainer("postgres:17-alpine")
        .with_exposed_ports(5432)
        .with_env("POSTGRES_USER", OWNER)
        .with_env("POSTGRES_DB", "monolith")
        .with_env("POSTGRES_PASSWORD_FILE", "/run/secrets/postgres_password")
        .with_env("POSTGRES_APP_USER", APP)
        .with_env("POSTGRES_APP_PASSWORD_FILE", "/run/secrets/postgres_app_password")
        .with_env("POSTGRES_ASSISTANT_PASSWORD_FILE", "/run/secrets/postgres_assistant_password")
        .with_volume_mapping(str(INIT), "/docker-entrypoint-initdb.d", "ro")
        .with_volume_mapping(str(secrets), "/run/secrets", "ro")
        .waiting_for(
            LogMessageWaitStrategy("database system is ready to accept connections", times=2)
        )
    )
    with container:
        yield container, int(container.get_exposed_port(5432))


def connect(port: int, user: str, password: str) -> psycopg.Connection[tuple[object, ...]]:
    return psycopg.connect(
        host="localhost",
        port=port,
        dbname="monolith",
        user=user,
        password=password,
        autocommit=True,
    )


def test_a_fresh_volume_initialises_and_the_role_follows_the_migrations(
    fresh_database: tuple[DockerContainer, int],
) -> None:
    container, port = fresh_database
    owner_url = (
        f"postgresql+psycopg://{OWNER}:postgres_password-0123456789@localhost:{port}/monolith"
    )

    deadline = time.monotonic() + 60
    while True:
        try:
            connect(port, OWNER, "postgres_password-0123456789").close()
            break
        except psycopg.OperationalError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.5)

    command.upgrade(alembic_config(owner_url), "head")
    again = container.exec(["sh", "/docker-entrypoint-initdb.d/20-assistant-role.sh"])
    with connect(port, ROLE, "postgres_assistant_password-0123456789") as connection:
        connection.execute("SELECT count(*) FROM assistant.sessions")
        with pytest.raises(errors.InsufficientPrivilege):
            connection.execute("SELECT 1 FROM public.users")
        with pytest.raises(errors.InsufficientPrivilege):
            connection.execute("INSERT INTO assistant.sessions (id) VALUES (gen_random_uuid())")
    with connect(port, APP, "postgres_app_password-0123456789") as connection:
        connection.execute("SELECT count(*) FROM assistant.sessions")
        connection.execute("SELECT count(*) FROM public.users")

    assert again.exit_code == 0, again.output
