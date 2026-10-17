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
from tests._doubles import stub_gate
from tests.integration._playbook_factory import insert_user

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from src.app.domain.users.value_objects.user_id import UserId

pytestmark = pytest.mark.integration

NOW = datetime(2026, 9, 12, 12, 0, tzinfo=UTC)


def _step(name: str) -> NewStepCommand:
    return NewStepCommand(payload=PackagePayload(module="package", name=name))


async def _playbook_for(session: AsyncSession, owner: UserId, title: str) -> str:
    created = await CreatePlaybook(
        SqlAlchemyPlaybookRepository(session),
        SqlAlchemyStepRepository(session),
        SqlAlchemyCompiledScriptRepository(session),
        stub_gate(),
        SqlAlchemyUnitOfWork(session),
    ).execute(owner, NewPlaybookCommand(title=title, os_target="ubuntu", steps=[_step("nginx")]))
    return str(created.summary.id)


async def _deactivate(session: AsyncSession, owner: UserId, *, days_ago: int) -> None:
    await session.execute(
        text("UPDATE users SET deleted_at = :when WHERE id = :id"),
        {"when": NOW - timedelta(days=days_ago), "id": owner.value},
    )


def _purge(session: AsyncSession) -> PurgeAccounts:
    from src.app.infrastructure.persistence.sqlalchemy.advisory_lock import PostgresAdvisoryLock
    from src.app.infrastructure.persistence.sqlalchemy.repositories.user_repository import (
        SqlAlchemyUserRepository,
    )

    return PurgeAccounts(
        SqlAlchemyUserRepository(session),
        SqlAlchemyPlaybookRepository(session),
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
    public_id = await _playbook_for(session, owner, "Kept")
    private_id = await _playbook_for(session, owner, "Erased")
    # Directly in SQL because no endpoint can produce this state - visibility has no API
    # until the pull endpoint gives it meaning. Going through the API would silently
    # exercise the reassignment branch twice and prove nothing about the other one.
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


async def test_the_sweep_refuses_to_run_without_the_ghost(session: AsyncSession) -> None:
    """Deleting accounts with nowhere to put their content is the one outcome this job must
    never produce, so a missing ghost stops it before it touches anything."""
    owner = await insert_user(session, "orphan@example.com", "orphanuser")
    await _playbook_for(session, owner, "Kept")
    await _deactivate(session, owner, days_ago=31)
    await session.execute(text("DELETE FROM users WHERE username = 'ghost'"))
    await session.commit()

    with pytest.raises(GhostAccountMissingError):
        await _purge(session).execute(NOW)

    assert (
        await session.scalar(text("SELECT count(*) FROM users WHERE id = :id"), {"id": owner.value})
        == 1
    )
