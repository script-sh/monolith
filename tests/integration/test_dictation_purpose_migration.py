from __future__ import annotations

from typing import TYPE_CHECKING, Any
from uuid import uuid4

import pytest
from alembic import command
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from tests.conftest import alembic_config

if TYPE_CHECKING:
    from sqlalchemy import Connection, Engine

pytestmark = pytest.mark.integration

BEFORE_DICTATION = "b7d2e9a4c1f6"


def assignment(
    connection: Connection, ids: dict[str, Any], purpose: str, **columns: object
) -> None:
    names = ", ".join(columns)
    values = ", ".join(f":{name}" for name in columns)
    connection.execute(
        text(
            "INSERT INTO ai_assignments (workspace_id, purpose, provider_id, model, updated_at"
            f"{', ' + names if names else ''}) VALUES (:w, :purpose, :p, 'm', now()"
            f"{', ' + values if values else ''})"
        ),
        {"w": ids["workspace"], "p": ids["provider"], "purpose": purpose, **columns},
    )


def refused(engine: Engine, ids: dict[str, Any], purpose: str, **columns: object) -> bool:
    try:
        with engine.begin() as connection:
            assignment(connection, ids, purpose, **columns)
    except IntegrityError:
        return True
    return False


def usage(engine: Engine, workspace: object, purpose: str) -> None:
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO ai_usage (id, workspace_id, purpose, source, model, outcome) "
                "VALUES (:id, :w, :purpose, 'workspace', 'm', 'ok')"
            ),
            {"id": uuid4(), "w": workspace, "purpose": purpose},
        )


def test_dictation_rows_are_checked_and_the_downgrade_removes_them_and_narrows_the_checks(
    engine: Engine, migrated_url: str
) -> None:
    config = alembic_config(migrated_url)
    ids = {"workspace": uuid4(), "provider": uuid4()}
    try:
        with engine.begin() as connection:
            connection.execute(
                text("INSERT INTO workspaces (id, kind, name) VALUES (:w, 'team', 'W')"),
                {"w": ids["workspace"]},
            )
            connection.execute(
                text(
                    "INSERT INTO ai_providers (id, workspace_id, kind, name, key_sealed, "
                    "key_hint, created_at, updated_at) VALUES (:p, :w, 'openai', 'P', 'x', '', "
                    "now(), now())"
                ),
                {"p": ids["provider"], "w": ids["workspace"]},
            )
        checks_at_head = (
            refused(engine, ids, "explain", usd_per_minute="0.006"),
            refused(engine, ids, "transcribe", input_usd_per_mtok="1", output_usd_per_mtok="2"),
            refused(engine, ids, "transcribe", usd_per_minute="-1"),
        )
        with engine.begin() as connection:
            assignment(connection, ids, "transcribe", usd_per_minute="0.006")
            assignment(connection, ids, "generate")
        usage(engine, ids["workspace"], "transcribe")
        usage(engine, ids["workspace"], "generate")

        command.downgrade(config, BEFORE_DICTATION)
        with engine.connect() as connection:
            kept = connection.execute(
                text(
                    "SELECT (SELECT count(*) FROM ai_assignments WHERE workspace_id = :w), "
                    "(SELECT count(*) FROM ai_usage WHERE workspace_id = :w)"
                ),
                {"w": ids["workspace"]},
            ).one()
            columns = {
                (table, column["name"])
                for table in ("ai_assignments", "ai_usage")
                for column in inspect(connection).get_columns(table)
            }
        narrowed = refused(engine, ids, "transcribe")

        command.upgrade(config, "head")
        accepted = not refused(engine, ids, "transcribe", usd_per_minute="0.006")
    finally:
        command.upgrade(config, "head")

    assert checks_at_head == (True, True, True)
    assert tuple(kept) == (1, 1)
    assert ("ai_assignments", "usd_per_minute") not in columns
    assert ("ai_usage", "audio_ms") not in columns
    assert narrowed is True
    assert accepted is True
