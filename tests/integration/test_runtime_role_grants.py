"""The runtime role on a database laid out as the deploy lays it out (`DEPLOY_SPEC.md` P14, P15):
a bootstrap superuser, a non-superuser schema owner that runs the migrations, and the app role
that cannot rewrite the content store or the audit trail."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import psycopg
import pytest
from alembic import command
from psycopg import errors
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from testcontainers.core.container import DockerContainer
from testcontainers.core.wait_strategies import LogMessageWaitStrategy

from src.app.domain.playbooks.value_objects.origin import Origin
from src.app.infrastructure.blobs.postgres_blob_store import PostgresBlobStore
from src.app.infrastructure.persistence.sqlalchemy.repositories.run_repository import (
    SqlAlchemyRunRepository,
)
from tests.conftest import alembic_config
from tests.integration._playbook_factory import insert_user
from tests.integration.test_pull_counter import current_version
from tests.integration.test_purge_with_playbooks import _playbook_for
from tests.integration.test_run_repository import _report

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Iterator

    from sqlalchemy.ext.asyncio import AsyncSession

pytestmark = pytest.mark.integration

INIT = Path(__file__).resolve().parents[2] / "docker" / "postgres-init"
SUPERUSER = "postgres"
OWNER = "monolith_owner"
APP = "monolith_app"
GUARDED = (
    "compiled_scripts",
    "steps",
    "playbook_version_steps",
    "workspace_events",
    "pull_events",
    "version_runs",
    "operator_events",
    "blobs",
    "version_signatures",
)


def _password(name: str) -> str:
    return f"{name}-0123456789"


def connect(port: int, user: str, password: str) -> psycopg.Connection[tuple[object, ...]]:
    return psycopg.connect(
        host="localhost",
        port=port,
        dbname="monolith",
        user=user,
        password=password,
        autocommit=True,
    )


def as_owner(port: int) -> psycopg.Connection[tuple[object, ...]]:
    return connect(port, OWNER, _password("postgres_password"))


def as_app(port: int) -> psycopg.Connection[tuple[object, ...]]:
    return connect(port, APP, _password("postgres_app_password"))


@pytest.fixture(scope="module")
def deployed(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[DockerContainer, int]]:
    secrets = tmp_path_factory.mktemp("deploy-secrets")
    secrets.chmod(0o755)
    for name in (
        "postgres_superuser_password",
        "postgres_password",
        "postgres_app_password",
        "postgres_assistant_password",
    ):
        (secrets / name).write_text(_password(name))
    container = (
        DockerContainer("postgres:17-alpine")
        .with_exposed_ports(5432)
        .with_env("POSTGRES_USER", SUPERUSER)
        .with_env("POSTGRES_PASSWORD_FILE", "/run/secrets/postgres_superuser_password")
        .with_env("POSTGRES_MIGRATOR_USER", OWNER)
        .with_env("POSTGRES_MIGRATOR_PASSWORD_FILE", "/run/secrets/postgres_password")
        .with_env("POSTGRES_DB", "monolith")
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
        port = int(container.get_exposed_port(5432))
        deadline = time.monotonic() + 60
        while True:
            try:
                as_owner(port).close()
                break
            except psycopg.OperationalError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.5)
        owner_url = (
            f"postgresql+psycopg://{OWNER}:{_password('postgres_password')}"
            f"@localhost:{port}/monolith"
        )
        with pytest.MonkeyPatch.context() as patch:
            patch.setenv("POSTGRES_USER", APP)
            command.upgrade(alembic_config(owner_url), "head")
        for script in ("05-owner-role.sh", "10-app-role.sh"):
            rerun = container.exec(["sh", f"/docker-entrypoint-initdb.d/{script}"])
            assert rerun.exit_code == 0, rerun.output
        yield container, port


@pytest.fixture
async def app_session(deployed: tuple[DockerContainer, int]) -> AsyncIterator[AsyncSession]:
    _, port = deployed
    engine = create_async_engine(
        f"postgresql+psycopg://{APP}:{_password('postgres_app_password')}@localhost:{port}/monolith"
    )
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as opened:
            yield opened
    finally:
        await engine.dispose()


def test_the_owner_is_no_superuser_and_the_app_role_cannot_rewrite_history(
    deployed: tuple[DockerContainer, int],
) -> None:
    """After the migration and a re-run of the role scripts, which grant DML on every table
    again before applying the revokes."""
    _, port = deployed
    with as_owner(port) as owner:
        superuser = owner.execute(
            "SELECT rolsuper FROM pg_roles WHERE rolname = current_user"
        ).fetchone()
        partitions = [
            row[0]
            for row in owner.execute(
                "SELECT c.relname FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid "
                "WHERE i.inhparent = 'operator_events'::regclass"
            ).fetchall()
        ]
        granted = {
            (table, privilege): owner.execute(
                "SELECT has_table_privilege(%s, %s, %s)", (APP, table, privilege)
            ).fetchone()
            for table in (*GUARDED, *partitions)
            for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE")
        }
        touch = owner.execute(
            "SELECT has_column_privilege(%s, 'blobs', 'touched_at', 'UPDATE'), "
            "has_column_privilege(%s, 'blobs', 'data', 'UPDATE'), "
            "has_table_privilege(%s, 'alembic_version', 'SELECT'), "
            "has_table_privilege(%s, 'playbooks', 'DELETE')",
            (APP, APP, APP, APP),
        ).fetchone()
    with as_app(port) as app:
        with pytest.raises(errors.InsufficientPrivilege):
            app.execute("DELETE FROM steps")
        with pytest.raises(errors.InsufficientPrivilege):
            app.execute("UPDATE workspace_events SET action = 'x'")

    assert superuser == (False,)
    assert partitions
    refused = {key for key, value in granted.items() if value == (True,)}
    assert refused == {
        (table, privilege)
        for table in (*GUARDED, *partitions)
        for privilege in ("SELECT", "INSERT")
    }
    assert touch == (True, False, False, True)


async def test_the_app_role_still_writes_once_and_cascades_a_playbook_away(
    deployed: tuple[DockerContainer, int], app_session: AsyncSession
) -> None:
    """`put`'s ON CONFLICT updates `touched_at`; deleting a playbook removes its versions,
    assembly rows and runs through foreign keys, which act as the table owner."""
    _, port = deployed
    blobs = PostgresBlobStore(app_session)
    first = await blobs.put(b"facts")
    second = await blobs.put(b"facts")
    await app_session.commit()
    author = await insert_user(app_session, "cascade@example.com", "cascadeuser")
    await app_session.commit()
    playbook = await _playbook_for(app_session, author, "Cascaded")
    version = await current_version(app_session, playbook)
    await SqlAlchemyRunRepository(app_session).add(
        _report(version, exit_code=0), Origin.anonymous("203.0.113.7", public=False)
    )
    await app_session.commit()

    await app_session.execute(text("DELETE FROM playbooks WHERE id = :id"), {"id": playbook})
    await app_session.commit()

    with as_owner(port) as owner:
        left = owner.execute(
            "SELECT (SELECT count(*) FROM playbook_versions WHERE id = %(v)s), "
            "(SELECT count(*) FROM playbook_version_steps WHERE version_id = %(v)s), "
            "(SELECT count(*) FROM version_runs WHERE version_id = %(v)s), "
            "(SELECT count(*) FROM blobs WHERE hash = %(h)s)",
            {"v": version.value, "h": first},
        ).fetchone()
    assert first == second
    assert left == (0, 0, 0, 1)


async def test_the_prune_functions_do_not_go_below_their_floors(
    deployed: tuple[DockerContainer, int], app_session: AsyncSession
) -> None:
    """Each called by the app role with the most destructive arguments it could pass."""
    _, port = deployed
    now = datetime.now(UTC)
    author = await insert_user(app_session, "floors@example.com", "floorsuser")
    await app_session.commit()
    playbook = await _playbook_for(app_session, author, "Floors")
    version = await current_version(app_session, playbook)
    runs = SqlAlchemyRunRepository(app_session)
    for attempt in range(103):
        await runs.add(
            _report(version, exit_code=attempt), Origin.anonymous("203.0.113.7", public=False)
        )
    workspace = await app_session.scalar(
        text("SELECT workspace_id FROM playbooks WHERE id = :id"), {"id": playbook}
    )
    for days in (10, 400):
        await app_session.execute(
            text(
                "INSERT INTO workspace_events (workspace_id, action, created_at) "
                "VALUES (:workspace, 'floor.test', :at)"
            ),
            {"workspace": workspace, "at": now - timedelta(days=days)},
        )
    for days in (10, 100):
        await app_session.execute(
            text(
                "INSERT INTO pull_events (playbook_id, version_id, pulled_at, kind, identity_key,"
                " cached) VALUES (:playbook, :version, :at, 'anonymous', 'floor', false)"
            ),
            {"playbook": playbook, "version": version.value, "at": now - timedelta(days=days)},
        )
    for data, age in (
        (b"fresh-orphan", timedelta(minutes=30)),
        (b"old-orphan", timedelta(hours=2)),
    ):
        await app_session.execute(
            text(
                "INSERT INTO blobs (hash, size, data, touched_at) "
                "VALUES (encode(sha256(:data), 'hex'), length(:data), :data, :at)"
            ),
            {"data": data, "at": now - age},
        )
    await app_session.commit()

    removed = await app_session.execute(
        text(
            "SELECT prune_workspace_events(:future, 1000), prune_pull_events(:future, 1000), "
            "prune_blobs(0, 1000)"
        ),
        {"future": now + timedelta(days=1)},
    )
    counts = removed.one()
    await app_session.execute(
        text("SELECT trim_version_runs(:version, 0)"), {"version": version.value}
    )
    await app_session.commit()

    with as_owner(port) as owner:
        kept = owner.execute(
            "SELECT (SELECT count(*) FROM workspace_events WHERE action = 'floor.test'), "
            "(SELECT count(*) FROM pull_events WHERE identity_key = 'floor'), "
            "(SELECT count(*) FROM version_runs WHERE version_id = %s), "
            "(SELECT count(*) FROM blobs WHERE data = 'fresh-orphan'::bytea)",
            (version.value,),
        ).fetchone()
    assert tuple(counts) == (1, 1, 1)
    assert kept == (1, 1, 100, 1)


def test_a_partition_created_later_carries_the_revokes(
    deployed: tuple[DockerContainer, int],
) -> None:
    """`operator_events_maintain()` runs as the app role from the jobs container and creates
    next months' partitions as the owner, whose default privileges would grant DML."""
    _, port = deployed
    with as_owner(port) as owner:
        newest = owner.execute(
            "SELECT max(c.relname) FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid "
            "WHERE i.inhparent = 'operator_events'::regclass"
        ).fetchone()
        assert newest is not None
        child = str(newest[0])
        owner.execute(f'DROP TABLE "{child}"')
    with as_app(port) as app:
        app.execute("SELECT operator_events_maintain()")
    with as_owner(port) as owner:
        privileges = owner.execute(
            "SELECT has_table_privilege(%(r)s, %(t)s, 'SELECT'), "
            "has_table_privilege(%(r)s, %(t)s, 'UPDATE'), "
            "has_table_privilege(%(r)s, %(t)s, 'DELETE')",
            {"r": APP, "t": child},
        ).fetchone()

    assert privileges == (True, False, False)
