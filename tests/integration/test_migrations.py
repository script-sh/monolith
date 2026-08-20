from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from alembic import command
from sqlalchemy import DateTime, inspect, text

from tests.conftest import alembic_config

if TYPE_CHECKING:
    from sqlalchemy import Engine

pytestmark = pytest.mark.integration

EXPECTED_USER_COLUMNS = {
    "id": False,
    "email": False,
    "username": True,
    "password_hash": True,
    "email_verified_at": True,
    "username_claimed_at": True,
    "confusable_skeleton": True,
    "created_at": False,
    "updated_at": False,
    "deleted_at": True,
}


def test_it_creates_both_identity_tables(engine: Engine) -> None:
    with engine.connect() as connection:
        tables = set(inspect(connection).get_table_names())

    assert {"users", "refresh_tokens", "retired_usernames"} <= tables


def test_users_has_the_designed_columns_and_nullability(engine: Engine) -> None:
    with engine.connect() as connection:
        columns = {column["name"]: column for column in inspect(connection).get_columns("users")}

    assert set(columns) == set(EXPECTED_USER_COLUMNS)
    for name, nullable in EXPECTED_USER_COLUMNS.items():
        assert columns[name]["nullable"] is nullable, name


@pytest.mark.parametrize(
    ("table", "column"),
    [
        ("users", "email_verified_at"),
        ("users", "created_at"),
        ("users", "updated_at"),
        ("users", "deleted_at"),
        ("refresh_tokens", "issued_at"),
        ("refresh_tokens", "expires_at"),
        ("refresh_tokens", "revoked_at"),
    ],
)
def test_every_timestamp_carries_a_timezone(engine: Engine, table: str, column: str) -> None:
    """A naive column would silently break every expiry comparison against an aware datetime."""
    with engine.connect() as connection:
        columns = {c["name"]: c for c in inspect(connection).get_columns(table)}

    column_type = columns[column]["type"]
    assert isinstance(column_type, DateTime)
    assert column_type.timezone is True


def test_unique_and_primary_constraints_use_the_naming_convention(engine: Engine) -> None:
    with engine.connect() as connection:
        inspector = inspect(connection)
        unique = {c["name"] for c in inspector.get_unique_constraints("users")}
        users_pk = inspector.get_pk_constraint("users")["name"]
        tokens_pk = inspector.get_pk_constraint("refresh_tokens")["name"]

    assert unique == {"uq_users_email", "uq_users_username", "uq_users_confusable_skeleton"}
    assert users_pk == "pk_users"
    assert tokens_pk == "pk_refresh_tokens"


def test_refresh_tokens_reference_users(engine: Engine) -> None:
    with engine.connect() as connection:
        foreign_keys = inspect(connection).get_foreign_keys("refresh_tokens")

    assert len(foreign_keys) == 1
    assert foreign_keys[0]["name"] == "fk_refresh_tokens_user_id_users"
    assert foreign_keys[0]["referred_table"] == "users"
    assert foreign_keys[0]["constrained_columns"] == ["user_id"]


def test_the_revoke_all_index_is_partial(engine: Engine) -> None:
    """revoke_all_for_user only touches unrevoked rows, so the index must exclude the rest."""
    with engine.connect() as connection:
        definition = connection.execute(
            text(
                "select indexdef from pg_indexes "
                "where indexname = 'ix_refresh_tokens_user_id_unrevoked'"
            )
        ).scalar_one()

    assert "revoked_at IS NULL" in definition


def test_the_migration_reverses_and_reapplies(engine: Engine, migrated_url: str) -> None:
    config = alembic_config(migrated_url)

    command.downgrade(config, "base")
    with engine.connect() as connection:
        after_downgrade = set(inspect(connection).get_table_names())

    command.upgrade(config, "head")
    with engine.connect() as connection:
        after_upgrade = set(inspect(connection).get_table_names())

    assert not {"users", "refresh_tokens"} & after_downgrade
    assert {"users", "refresh_tokens"} <= after_upgrade
