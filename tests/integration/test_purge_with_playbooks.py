"""Purging an account that authored playbooks.

This is the one path in the slice that destroys data, and the one whose failure nobody sees:
the job runs out of band, so "it just stopped working" is invisible for thirty days.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import text

from src.app.application.jobs.purge_accounts import PurgeAccounts
from src.app.application.playbooks.dto.commands import NewPlaybookCommand, NewStepCommand
from src.app.application.playbooks.use_cases.create_playbook import CreatePlaybook
from src.app.domain.steps.payloads.modules import PackagePayload
from src.app.domain.users.errors.user_errors import GhostAccountMissingError
from src.app.infrastructure.persistence.sqlalchemy.repositories.compiled_script_repository import (
    SqlAlchemyCompiledScriptRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.playbook_repository import (
    SqlAlchemyPlaybookRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.step_repository import (
    SqlAlchemyStepRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.unit_of_work import SqlAlchemyUnitOfWork
from tests._doubles import NoApprovals, NoPolicy, RecordingTasks, principal, stub_gate
from tests.integration._playbook_factory import insert_user

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from src.app.domain.users.value_objects.user_id import UserId

pytestmark = pytest.mark.integration

NOW = datetime(2026, 9, 12, 12, 0, tzinfo=UTC)


def _step(name: str) -> NewStepCommand:
    return NewStepCommand(payload=PackagePayload(module="package", name=name))


async def _playbook_for(
    session: AsyncSession, owner: UserId, title: str, *, public: bool = False
) -> str:
    created = await CreatePlaybook(
        SqlAlchemyPlaybookRepository(session),
        SqlAlchemyStepRepository(session),
        SqlAlchemyCompiledScriptRepository(session),
        stub_gate(),
        SqlAlchemyUnitOfWork(session),
        NoPolicy(),
        NoApprovals(),
        RecordingTasks(),
    ).execute(
        principal(owner),
        NewPlaybookCommand(title=title, targets=("ubuntu",), steps=[_step("nginx")]),
    )
    if public:
        await session.execute(
            text("UPDATE playbooks SET visibility = 'public' WHERE id = :id"),
            {"id": str(created.summary.id)},
        )
    return str(created.summary.id)


async def _deactivate(session: AsyncSession, owner: UserId, *, days_ago: int) -> None:
    await session.execute(
        text("UPDATE users SET deleted_at = :when WHERE id = :id"),
        {"when": NOW - timedelta(days=days_ago), "id": owner.value},
    )


def _purge(session: AsyncSession) -> PurgeAccounts:
    from src.app.infrastructure.persistence.sqlalchemy.advisory_lock import PostgresAdvisoryLock
    from src.app.infrastructure.persistence.sqlalchemy.repositories.organization_repository import (
        SqlAlchemyOrganizationRepository,
    )
    from src.app.infrastructure.persistence.sqlalchemy.repositories.user_repository import (
        SqlAlchemyUserRepository,
    )
    from src.app.infrastructure.persistence.sqlalchemy.repositories.workspace_repository import (
        SqlAlchemyWorkspaceRepository,
    )

    return PurgeAccounts(
        SqlAlchemyUserRepository(session),
        SqlAlchemyPlaybookRepository(session),
        SqlAlchemyWorkspaceRepository(session),
        SqlAlchemyOrganizationRepository(session),
        PostgresAdvisoryLock(session),
        SqlAlchemyUnitOfWork(session),
        grace_period_days=30,
        ghost_username="ghost",
    )


async def test_a_departing_author_leaves_their_public_playbook_behind(
    session: AsyncSession,
) -> None:
    """The reason the ghost exists: somebody else's CI is pulling that URL, and it must keep
    working after its author is gone."""
    owner = await insert_user(session, "leaving@example.com", "leavinguser")
    public_id = await _playbook_for(session, owner, "Kept", public=True)
    private_id = await _playbook_for(session, owner, "Erased")
    # Directly in SQL so this test does not depend on the access endpoint's own behaviour:
    # what matters here is only that one row is private and the other is not.
    await session.execute(
        text("UPDATE playbooks SET visibility = 'private' WHERE id = :id"), {"id": private_id}
    )
    await _deactivate(session, owner, days_ago=31)
    await session.commit()

    report = await _purge(session).execute(NOW)

    assert report.purged == 1
    assert report.reassigned == 1
    assert report.destroyed == 1

    kept_owner = await session.scalar(
        text(
            "SELECT u.username FROM playbooks p JOIN users u ON u.id = p.user_id WHERE p.id = :id"
        ),
        {"id": public_id},
    )
    assert kept_owner == "ghost"

    assert (
        await session.scalar(
            text("SELECT count(*) FROM playbooks WHERE id = :id"), {"id": private_id}
        )
        == 0
    )
    assert (
        await session.scalar(text("SELECT count(*) FROM users WHERE id = :id"), {"id": owner.value})
        == 0
    )
    # Retired so the departed identity can never be reissued.
    assert (
        await session.scalar(
            text("SELECT count(*) FROM retired_usernames WHERE username = 'leavinguser'")
        )
        == 1
    )
    # Global, shared and impersonal: they survive whoever wrote them.
    assert await session.scalar(text("SELECT count(*) FROM steps")) == 1


async def test_ip_rules_go_with_a_destroyed_playbook_and_stay_with_a_kept_one(
    session: AsyncSession,
) -> None:
    """The purge deletes private playbooks with a plain DELETE. Without `ON DELETE CASCADE` on the
    rule table - which `DESIGN.md` §3 originally omitted - one rule on one private playbook would
    fail the whole purge on the foreign key, and nobody would see it for thirty days."""
    owner = await insert_user(session, "ruled@example.com", "ruleduser")
    public_id = await _playbook_for(session, owner, "Kept", public=True)
    private_id = await _playbook_for(session, owner, "Erased")
    await session.execute(
        text("UPDATE playbooks SET visibility = 'private' WHERE id = :id"), {"id": private_id}
    )
    for playbook_id, mode in ((private_id, "allow"), (public_id, "deny")):
        await session.execute(
            text(
                "INSERT INTO playbook_ip_rules (playbook_id, mode, cidr) "
                "VALUES (:id, :mode, '203.0.113.0/24')"
            ),
            {"id": playbook_id, "mode": mode},
        )
    await _deactivate(session, owner, days_ago=31)
    await session.commit()

    report = await _purge(session).execute(NOW)

    assert (report.purged, report.destroyed, report.reassigned) == (1, 1, 1)
    remaining = (
        await session.execute(text("SELECT playbook_id::text, mode FROM playbook_ip_rules"))
    ).all()
    assert [(str(pid), mode) for pid, mode in remaining] == [(public_id, "deny")]


async def test_tags_and_pull_counts_go_with_a_destroyed_playbook(session: AsyncSession) -> None:
    """Both tables hang off the rows the purge deletes with a plain DELETE, the same trap the IP
    rules were: without the cascade one tag or one counted pull fails the purge for the owner."""
    owner = await insert_user(session, "counted@example.com", "counteduser")
    private_id = await _playbook_for(session, owner, "Erased")
    await session.execute(
        text("UPDATE playbooks SET visibility = 'private' WHERE id = :id"), {"id": private_id}
    )
    await session.execute(
        text("INSERT INTO playbook_tags (playbook_id, tag) VALUES (:id, 'web')"), {"id": private_id}
    )
    await session.execute(
        text(
            "INSERT INTO version_pull_stats (version_id, pull_count, last_pulled_at) "
            "SELECT current_version_id, 3, now() FROM playbooks WHERE id = :id"
        ),
        {"id": private_id},
    )
    await _deactivate(session, owner, days_ago=31)
    await session.commit()

    report = await _purge(session).execute(NOW)

    assert (report.purged, report.destroyed) == (1, 1)
    left = await session.scalar(
        text(
            "SELECT (SELECT count(*) FROM playbook_tags) "
            "+ (SELECT count(*) FROM version_pull_stats)"
        )
    )
    assert left == 0


async def test_the_sweep_refuses_to_run_without_the_ghost(session: AsyncSession) -> None:
    """Deleting accounts with nowhere to put their content is the one outcome this job must
    never produce, so a missing ghost stops it before it touches anything."""
    owner = await insert_user(session, "orphan@example.com", "orphanuser")
    await _playbook_for(session, owner, "Kept")
    await _deactivate(session, owner, days_ago=31)
    await session.execute(
        text(
            "DELETE FROM workspaces WHERE personal_owner_id = "
            "(SELECT id FROM users WHERE username = 'ghost')"
        )
    )
    await session.execute(text("DELETE FROM users WHERE username = 'ghost'"))
    await session.commit()

    with pytest.raises(GhostAccountMissingError):
        await _purge(session).execute(NOW)

    assert (
        await session.scalar(text("SELECT count(*) FROM users WHERE id = :id"), {"id": owner.value})
        == 1
    )


async def test_an_organisation_keeps_what_a_departing_member_wrote_for_it(
    session: AsyncSession,
) -> None:
    """WORKSPACES_SPEC K20: private or not, it was written for the organisation, so it stays
    there and only its author column moves to the ghost. The personal workspace goes, after its
    public playbook has moved to the ghost's."""
    owner = await insert_user(session, "boss@example.com", "bossuser")
    leaving = await insert_user(session, "leaver@example.com", "leaveruser")
    team = await session.scalar(
        text(
            "INSERT INTO workspaces (id, kind, name) VALUES (gen_random_uuid(), "
            "'team', 'Acme') RETURNING id"
        )
    )
    await session.execute(
        text(
            "INSERT INTO workspace_members (workspace_id, user_id, role) "
            "VALUES (:team, :owner, 'owner'), (:team, :leaving, 'editor')"
        ),
        {"team": team, "owner": owner.value, "leaving": leaving.value},
    )
    team_playbook = await _playbook_for(session, leaving, "Team")
    personal_playbook = await _playbook_for(session, leaving, "Personal", public=True)
    await session.execute(
        text("UPDATE playbooks SET workspace_id = :team, visibility = 'private' WHERE id = :id"),
        {"team": team, "id": team_playbook},
    )
    await _deactivate(session, leaving, days_ago=31)
    await session.commit()

    report = await _purge(session).execute(NOW)

    assert report.purged == 1
    rows = (
        await session.execute(
            text(
                "SELECT p.id::text, u.username, w.kind FROM playbooks p "
                "JOIN users u ON u.id = p.user_id JOIN workspaces w ON w.id = p.workspace_id "
                "WHERE p.id IN (:team_playbook, :personal_playbook)"
            ),
            {"team_playbook": team_playbook, "personal_playbook": personal_playbook},
        )
    ).all()
    assert {tuple(row) for row in rows} == {
        (team_playbook, "ghost", "team"),
        (personal_playbook, "ghost", "personal"),
    }
    assert (
        await session.scalar(
            text("SELECT count(*) FROM workspaces WHERE personal_owner_id = :id"),
            {"id": leaving.value},
        )
        == 0
    )
    assert (
        await session.scalar(
            text("SELECT count(*) FROM workspace_members WHERE workspace_id = :team"),
            {"team": team},
        )
        == 1
    )
