from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import uuid4

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import DateTime, inspect, text
from sqlalchemy.exc import IntegrityError

from src.app.infrastructure.persistence.sqlalchemy.database import Base
from tests.conftest import alembic_config

if TYPE_CHECKING:
    from sqlalchemy import Engine

pytestmark = pytest.mark.integration

RETIRING = {("compiled_scripts", "script"), ("machines", "facts")}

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


def test_every_check_constraint_uses_the_naming_convention(engine: Engine) -> None:
    """The first CheckConstraints in this repository, so the `ck` half of the naming
    convention is derived-correct but never yet exercised. Read the names back from the
    catalogue rather than trusting the derivation: a wrong one makes a later drop_constraint
    fail on a database that can then no longer be downgraded cleanly."""
    with engine.connect() as connection:
        inspector = inspect(connection)
        names = {
            table: {c["name"] for c in inspector.get_check_constraints(table)}
            for table in ("playbooks", "playbook_versions", "playbook_version_steps")
        }

    assert "ck_playbooks_visibility" in names["playbooks"]
    assert "ck_playbook_versions_version_number_positive" in names["playbook_versions"]
    assert "ck_playbook_version_steps_step_index_non_negative" in names["playbook_version_steps"]


def test_the_visibility_constraint_refuses_a_third_value(engine: Engine) -> None:
    """The purge partitions every departing user's playbooks on this column. A value outside
    the two would match neither branch, leave a row referencing the user, and wedge the sweep
    permanently - so the constraint is what keeps that partition total at the source."""
    with engine.connect() as connection:
        user_id = connection.execute(
            text("SELECT id FROM users WHERE username = 'ghost'")
        ).scalar_one()
        version_id = uuid4()
        playbook_id = uuid4()

        with pytest.raises(IntegrityError, match="ck_playbooks_visibility"):
            connection.execute(
                text(
                    "INSERT INTO playbooks (id, workspace_id, user_id, title, os_target, targets, "
                    "visibility, current_version_id) VALUES (:pb, (SELECT id FROM workspaces "
                    "WHERE personal_owner_id = :user), :user, 't', 'ubuntu', '{ubuntu}', "
                    "'unknown', :ver)"
                ),
                {"pb": playbook_id, "user": user_id, "ver": version_id},
            )
        connection.rollback()


def test_the_current_version_foreign_key_is_deferred(engine: Engine) -> None:
    """If it were not, the playbook row could never be inserted at all: it points at a version
    row that does not exist until later in the same transaction."""
    with engine.connect() as connection:
        definition = connection.execute(
            text(
                "SELECT condeferrable, condeferred FROM pg_constraint "
                "WHERE conname = 'fk_playbooks_current_version_id_playbook_versions'"
            )
        ).one()

    assert definition.condeferrable is True
    assert definition.condeferred is True


def test_the_ghost_account_is_seeded_and_never_purgeable(engine: Engine) -> None:
    """Looked up by username at runtime because its bigserial id is not stable - three test
    fixtures truncate users with RESTART IDENTITY. deleted_at staying NULL is what keeps
    list_purgeable, which filters deleted_at IS NOT NULL, structurally unable to see it."""
    with engine.connect() as connection:
        ghost = connection.execute(
            text(
                "SELECT email, password_hash, confusable_skeleton, deleted_at "
                "FROM users WHERE username = 'ghost'"
            )
        ).one()

    assert ghost.email.endswith(".invalid")
    assert ghost.password_hash is None
    assert ghost.deleted_at is None
    # Set so nobody can register `gh0st` and pass for the account that holds departed users'
    # playbooks: the confusable fold maps 0 to o.
    assert ghost.confusable_skeleton == "ghost"


def test_the_migration_matches_the_models(engine: Engine) -> None:
    """The migration is hand-written, so nothing otherwise stops it drifting from the models
    it is supposed to create - and the drift would only show up as a query failing in
    production against a column the ORM believes exists."""
    with engine.connect() as connection:
        context = MigrationContext.configure(connection)
        difference = [
            change
            for change in compare_metadata(context, Base.metadata)
            if not (change[0] == "remove_column" and (change[2], change[3].name) in RETIRING)
        ]

    assert difference == [], difference


def test_the_migration_reverses_and_reapplies(engine: Engine, migrated_url: str) -> None:
    config = alembic_config(migrated_url)

    command.downgrade(config, "base")
    with engine.connect() as connection:
        after_downgrade = set(inspect(connection).get_table_names())

    command.upgrade(config, "head")
    with engine.connect() as connection:
        after_upgrade = set(inspect(connection).get_table_names())

    assert not {"users", "refresh_tokens", "playbooks", "steps"} & after_downgrade
    assert {"users", "refresh_tokens", "playbooks", "steps", "modules"} <= after_upgrade


def test_the_workspace_backfill_gives_every_playbook_its_authors_workspace(
    engine: Engine, migrated_url: str
) -> None:
    """WORKSPACES_SPEC K4: rows that existed before tenancy land in their author's personal
    workspace, and every user - the ghost included - comes out owning exactly one."""
    config = alembic_config(migrated_url)
    command.downgrade(config, "c4e7a2b9d1f6")
    playbook_id, version_id = uuid4(), uuid4()
    try:
        with engine.begin() as connection:
            author = connection.execute(
                text(
                    "INSERT INTO users (email, username, confusable_skeleton) "
                    "VALUES ('legacy@example.com', 'legacy', 'legacy') RETURNING id"
                )
            ).scalar_one()
            connection.execute(
                text(
                    "INSERT INTO playbooks (id, user_id, title, os_target, current_version_id) "
                    "VALUES (:pb, :user, 'Old', 'ubuntu', :ver)"
                ),
                {"pb": playbook_id, "user": author, "ver": version_id},
            )
            connection.execute(
                text(
                    "INSERT INTO playbook_versions (id, playbook_id, version_number, os_target) "
                    "VALUES (:ver, :pb, 1, 'ubuntu')"
                ),
                {"pb": playbook_id, "ver": version_id},
            )
        command.upgrade(config, "head")

        with engine.connect() as connection:
            landed = connection.execute(
                text(
                    "SELECT w.kind, w.personal_owner_id, m.role FROM playbooks p "
                    "JOIN workspaces w ON w.id = p.workspace_id "
                    "JOIN workspace_members m ON m.workspace_id = w.id AND m.user_id = :user "
                    "WHERE p.id = :pb"
                ),
                {"pb": playbook_id, "user": author},
            ).one()
            without_exactly_one = connection.execute(
                text(
                    "SELECT count(*) FROM users u WHERE (SELECT count(*) FROM workspaces w "
                    "WHERE w.personal_owner_id = u.id) <> 1"
                )
            ).scalar_one()

        assert tuple(landed) == ("personal", author, "owner")
        assert without_exactly_one == 0
    finally:
        command.upgrade(config, "head")
        with engine.begin() as connection:
            connection.execute(text("DELETE FROM playbooks WHERE id = :pb"), {"pb": playbook_id})
            connection.execute(
                text(
                    "DELETE FROM workspaces WHERE personal_owner_id = "
                    "(SELECT id FROM users WHERE username = 'legacy')"
                )
            )
            connection.execute(text("DELETE FROM users WHERE username = 'legacy'"))
