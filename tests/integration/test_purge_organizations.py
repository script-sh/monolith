"""The purge order for organisations: a team row keeps its organisation alive (the foreign key is
`NO ACTION`), so the sweep takes teams first and an organisation only once none is left."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import text

from tests.integration._playbook_factory import insert_user
from tests.integration.test_purge_with_playbooks import _purge

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
ORGANIZATION = "6d0a3b1e-0000-4000-8000-000000000001"
TEAM = "6d0a3b1e-0000-4000-8000-000000000002"


async def _days_ago(session: AsyncSession, table: str, identifier: str, days: int) -> None:
    await session.execute(
        text(f"UPDATE {table} SET deleted_at = :at WHERE id = :id"),
        {"at": NOW - timedelta(days=days), "id": identifier},
    )
    await session.commit()


async def _count(session: AsyncSession, table: str, identifier: str) -> int:
    counted = await session.scalar(
        text(f"SELECT count(*) FROM {table} WHERE id = :id"), {"id": identifier}
    )
    return int(counted or 0)


async def test_an_organisation_waits_for_its_last_archived_team_and_keeps_its_invitation_row(
    session: AsyncSession,
) -> None:
    owner = await insert_user(session, "owner@example.com", "ownerone")
    await session.execute(
        text("INSERT INTO organizations (id, name) VALUES (:id, 'Acme')"), {"id": ORGANIZATION}
    )
    await session.execute(
        text(
            "INSERT INTO organization_members (organization_id, user_id, role) "
            "VALUES (:organization, :user, 'owner')"
        ),
        {"organization": ORGANIZATION, "user": owner.value},
    )
    await session.execute(
        text(
            "INSERT INTO workspaces (id, kind, name, organization_id) "
            "VALUES (:id, 'team', 'Core', :organization)"
        ),
        {"id": TEAM, "organization": ORGANIZATION},
    )
    await session.execute(
        text(
            "INSERT INTO organization_invitations (organization_id, email, role, team_id, "
            "team_role, token_hash, created_at, expires_at) VALUES (:organization, "
            "'guest@example.com', 'member', :team, 'editor', repeat('a', 64), :now, :now)"
        ),
        {"organization": ORGANIZATION, "team": TEAM, "now": NOW},
    )
    await _days_ago(session, "organizations", ORGANIZATION, 40)
    await _days_ago(session, "workspaces", TEAM, 1)

    early = await _purge(session).execute(NOW)

    assert (early.teams, early.organizations) == (0, 0)
    assert await _count(session, "organizations", ORGANIZATION) == 1

    await _days_ago(session, "workspaces", TEAM, 40)
    late = await _purge(session).execute(NOW)

    assert (late.teams, late.organizations) == (1, 1)
    assert await _count(session, "organizations", ORGANIZATION) == 0
    assert await _count(session, "workspaces", TEAM) == 0
    members = await session.scalar(text("SELECT count(*) FROM organization_members"))
    assert members == 0
