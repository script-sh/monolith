"""The pull audit is kept 90 days and not a second less (`MACHINES_SPEC.md` M15)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING
from uuid import UUID

import pytest
from sqlalchemy import text

from src.app.application.jobs.prune_pulls import PrunePullEvents
from src.app.domain.playbooks.repositories.machine_activity_repository import AUDIT_RETENTION
from src.app.infrastructure.persistence.sqlalchemy.advisory_lock import PostgresAdvisoryLock
from src.app.infrastructure.persistence.sqlalchemy.repositories.machine_activity_repository import (
    SqlAlchemyMachineActivityRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.unit_of_work import SqlAlchemyUnitOfWork
from tests.integration._playbook_factory import insert_user
from tests.integration.test_pull_counter import current_version
from tests.integration.test_purge_with_playbooks import _playbook_for

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

pytestmark = pytest.mark.integration

NOW = datetime(2026, 10, 31, 12, 0, tzinfo=UTC)


async def test_events_older_than_ninety_days_go_and_younger_ones_stay(
    session: AsyncSession,
) -> None:
    owner = await insert_user(session, "audit@example.com", "audituser")
    playbook_id = await _playbook_for(session, owner, "Audited")
    version = await current_version(session, playbook_id)
    for age in (AUDIT_RETENTION + timedelta(seconds=1), AUDIT_RETENTION - timedelta(seconds=1)):
        await session.execute(
            text(
                "INSERT INTO pull_events (playbook_id, version_id, pulled_at, kind, identity_key,"
                " cached) VALUES (:playbook, :version, :at, 'anonymous', 'ip:unknown', false)"
            ),
            {"playbook": UUID(playbook_id), "version": version.value, "at": NOW - age},
        )
    await session.commit()

    report = await PrunePullEvents(
        SqlAlchemyMachineActivityRepository(session),
        PostgresAdvisoryLock(session),
        SqlAlchemyUnitOfWork(session),
        batch_size=1,
    ).execute(NOW)

    left = await session.scalars(text("SELECT pulled_at FROM pull_events"))
    assert report.pruned == 1
    assert list(left) == [NOW - AUDIT_RETENTION + timedelta(seconds=1)]
