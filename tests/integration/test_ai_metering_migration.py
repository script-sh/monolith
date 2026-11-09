from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import uuid4

import pytest
from alembic import command
from sqlalchemy import inspect, text

from tests.conftest import alembic_config

if TYPE_CHECKING:
    from sqlalchemy import Engine

pytestmark = pytest.mark.integration

BEFORE_METERING = "a4d9e2c6b8f1"
TABLES = {"ai_budgets", "ai_reservations", "ai_usage"}


def test_the_metering_migration_goes_down_and_up_again(engine: Engine, migrated_url: str) -> None:
    config = alembic_config(migrated_url)
    command.downgrade(config, BEFORE_METERING)
    try:
        with engine.connect() as connection:
            gone = TABLES & set(inspect(connection).get_table_names())
            function = connection.execute(
                text("SELECT count(*) FROM pg_proc WHERE proname = 'ai_usage_maintain'")
            ).scalar_one()
        command.upgrade(config, "head")
        with engine.begin() as connection:
            present = set(inspect(connection).get_table_names()) >= TABLES
            connection.execute(
                text(
                    "INSERT INTO ai_usage (id, workspace_id, purpose, source, model, outcome) "
                    "VALUES (:id, :w, 'generate', 'workspace', 'm', 'ok')"
                ),
                {"id": uuid4(), "w": uuid4()},
            )
            connection.execute(text("DELETE FROM ai_usage"))
    finally:
        command.upgrade(config, "head")

    assert (gone, function, present) == (set(), 0, True)
