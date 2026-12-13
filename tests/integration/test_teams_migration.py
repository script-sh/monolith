"""M1 of ORGANIZATIONS_SPEC r5 against a real database: every former organisation becomes a
standalone team with everything it had, the downgrade refuses while an organisation exists and
works after the spec's removal SQL, and a purged team does not block its organisation."""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import UUID, uuid4

import pytest
from alembic import command
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from tests.conftest import alembic_config, seed_system_rows

if TYPE_CHECKING:
    from sqlalchemy import Connection, Engine

pytestmark = pytest.mark.integration

BEFORE = "d5a1f7c3e9b2"

REMOVE_ORGANIZATIONS = """
DELETE FROM ai_chat_models c USING ai_providers p
 WHERE c.provider_id = p.id AND p.organization_id IS NOT NULL;
DELETE FROM ai_assignments a USING ai_providers p
 WHERE a.provider_id = p.id AND p.organization_id IS NOT NULL;
UPDATE ai_chat_models SET is_default = true
 WHERE provider_id IS NULL
   AND workspace_id NOT IN (SELECT workspace_id FROM ai_chat_models WHERE is_default);
UPDATE workspaces SET organization_id = NULL WHERE organization_id IS NOT NULL;
DELETE FROM organizations;
"""


def seed_old_organization(connection: Connection) -> tuple[UUID, UUID, UUID]:
    user = connection.scalar(
        text(
            "INSERT INTO users (email, username, confusable_skeleton, username_claimed_at) "
            "VALUES ('m1@example.com', 'mone', 'mone', now()) RETURNING id"
        )
    )
    workspace, provider, personal = uuid4(), uuid4(), uuid4()
    connection.execute(
        text(
            "INSERT INTO workspaces (id, kind, name, personal_owner_id) VALUES "
            "(:w, 'organization', 'Acme', NULL), (:p, 'personal', 'Personal', :u)"
        ),
        {"w": workspace, "p": personal, "u": user},
    )
    connection.execute(
        text(
            "INSERT INTO workspace_members (workspace_id, user_id, role) VALUES (:w, :u, 'owner')"
        ),
        {"w": workspace, "u": user},
    )
    connection.execute(
        text(
            "INSERT INTO ai_providers (id, workspace_id, kind, name, key_sealed, key_hint, "
            "created_at, updated_at) VALUES (:p, :w, 'openai', 'Mine', 'x', '', now(), now())"
        ),
        {"p": provider, "w": workspace},
    )
    connection.execute(
        text(
            "INSERT INTO ai_assignments (workspace_id, purpose, provider_id, model, "
            "max_output_tokens, updated_at) VALUES (:w, 'generate', :p, 'gpt-x', 2048, now())"
        ),
        {"p": provider, "w": workspace},
    )
    connection.execute(
        text(
            "INSERT INTO ai_chat_models (id, workspace_id, provider_id, model, is_default) "
            "VALUES (gen_random_uuid(), :w, :p, 'gpt-x', true), "
            "(gen_random_uuid(), :w, NULL, NULL, false)"
        ),
        {"p": provider, "w": workspace},
    )
    return workspace, provider, personal


def test_the_migration_keeps_every_standalone_team_whole_and_the_downgrade_guards_organisations(
    engine: Engine, migrated_url: str
) -> None:
    config = alembic_config(migrated_url)
    with engine.begin() as connection:
        connection.exec_driver_sql(REMOVE_ORGANIZATIONS)
    try:
        command.downgrade(config, BEFORE)
        with engine.begin() as connection:
            connection.execute(text("TRUNCATE users, workspaces RESTART IDENTITY CASCADE"))
            workspace, provider, personal = seed_old_organization(connection)

        command.upgrade(config, "head")

        with engine.begin() as connection:
            kinds = dict(connection.execute(text("SELECT id, kind FROM workspaces")).tuples().all())
            held = connection.execute(
                text(
                    "SELECT p.workspace_id, p.organization_id, "
                    "(SELECT count(*) FROM ai_assignments WHERE provider_id = p.id), "
                    "(SELECT count(*) FROM ai_chat_models WHERE provider_id = p.id) "
                    "FROM ai_providers p WHERE p.id = :p"
                ),
                {"p": provider},
            ).one()
            members = connection.scalar(
                text("SELECT count(*) FROM workspace_members WHERE workspace_id = :w"),
                {"w": workspace},
            )
            organization = uuid4()
            connection.execute(
                text("INSERT INTO organizations (id, name) VALUES (:o, 'Org')"), {"o": organization}
            )
            connection.execute(
                text("UPDATE workspaces SET organization_id = :o WHERE id = :w"),
                {"o": organization, "w": workspace},
            )
            org_provider = uuid4()
            connection.execute(
                text(
                    "INSERT INTO ai_providers (id, organization_id, kind, name, key_sealed, "
                    "key_hint, created_at, updated_at) "
                    "VALUES (:p, :o, 'openai', 'Wallet', 'x', '', now(), now())"
                ),
                {"p": org_provider, "o": organization},
            )
            connection.execute(
                text(
                    "DELETE FROM ai_chat_models WHERE workspace_id = :w AND provider_id IS NOT NULL"
                ),
                {"w": workspace},
            )
            connection.execute(
                text(
                    "INSERT INTO ai_chat_models (id, workspace_id, provider_id, model, is_default) "
                    "VALUES (gen_random_uuid(), :w, :p, 'm', true)"
                ),
                {"w": workspace, "p": org_provider},
            )
            connection.execute(
                text(
                    "UPDATE ai_chat_models SET is_default = false "
                    "WHERE workspace_id = :w AND provider_id IS NULL"
                ),
                {"w": workspace},
            )

        with pytest.raises(DBAPIError, match="organizations exist"):
            command.downgrade(config, BEFORE)
        with engine.begin() as connection:
            still_there = connection.scalar(text("SELECT count(*) FROM organizations"))

        with engine.begin() as connection:
            connection.exec_driver_sql(REMOVE_ORGANIZATIONS)
            defaults = (
                connection.execute(
                    text(
                        "SELECT provider_id IS NULL, is_default "
                        "FROM ai_chat_models WHERE workspace_id = :w"
                    ),
                    {"w": workspace},
                )
                .tuples()
                .all()
            )
        command.downgrade(config, BEFORE)
        with engine.begin() as connection:
            restored = dict(
                connection.execute(text("SELECT id, kind FROM workspaces")).tuples().all()
            )
    finally:
        command.upgrade(config, "head")
        with engine.begin() as connection:
            connection.execute(text("TRUNCATE users, workspaces RESTART IDENTITY CASCADE"))
            seed_system_rows(connection)

    assert kinds == {workspace: "team", personal: "personal"}
    assert held == (workspace, None, 1, 1)
    assert members == 1
    assert still_there == 1
    assert defaults == [(True, True)]
    assert restored == {workspace: "organization", personal: "personal"}


def test_a_purged_team_leaves_its_accepted_organisation_invitation_in_place(
    engine: Engine,
) -> None:
    organization, team = uuid4(), uuid4()
    with engine.begin() as connection:
        connection.execute(
            text("INSERT INTO organizations (id, name) VALUES (:o, 'Org')"), {"o": organization}
        )
        connection.execute(
            text(
                "INSERT INTO workspaces (id, kind, name, organization_id) "
                "VALUES (:t, 'team', 'T', :o)"
            ),
            {"t": team, "o": organization},
        )
        connection.execute(
            text(
                "INSERT INTO organization_invitations (organization_id, email, role, team_id, "
                "team_role, token_hash, created_at, expires_at, accepted_at) VALUES "
                "(:o, 'a@example.com', 'member', :t, 'editor', 'h1', now(), now(), now())"
            ),
            {"o": organization, "t": team},
        )

        with pytest.raises(IntegrityError), connection.begin_nested():
            connection.execute(text("DELETE FROM organizations WHERE id = :o"), {"o": organization})

        connection.execute(text("DELETE FROM workspaces WHERE id = :t"), {"t": team})
        left = connection.execute(
            text("SELECT team_id, team_role FROM organization_invitations WHERE token_hash = 'h1'")
        ).one()
        connection.execute(text("DELETE FROM organizations WHERE id = :o"), {"o": organization})

    assert left == (None, "editor")
