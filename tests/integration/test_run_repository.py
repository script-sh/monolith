"""The per-version cap on stored runs (`RUN_HISTORY_SPEC.md` H8)."""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import UUID

import pytest
from sqlalchemy import text

from src.app.domain.playbooks.repositories.run_repository import RUNS_KEPT_PER_VERSION
from src.app.domain.playbooks.value_objects.identifiers import PlaybookId
from src.app.domain.playbooks.value_objects.origin import Origin
from src.app.domain.playbooks.value_objects.run_report import RunReport, RunStatus
from src.app.infrastructure.persistence.sqlalchemy.repositories.run_repository import (
    SqlAlchemyRunRepository,
)
from tests.integration._playbook_factory import insert_user
from tests.integration.test_pull_counter import current_version
from tests.integration.test_purge_with_playbooks import _playbook_for

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from src.app.domain.playbooks.value_objects.identifiers import VersionId

pytestmark = pytest.mark.integration


def _report(version_id: VersionId, *, exit_code: int) -> RunReport:
    return RunReport(
        version_id=version_id,
        status=RunStatus.OK if exit_code == 0 else RunStatus.FAILED,
        step=1,
        total=1,
        exit_code=exit_code,
        seconds=1,
        os=None,
        client_ip="203.0.113.7",
    )


async def test_a_version_keeps_only_its_newest_runs_and_others_are_untouched(
    session: AsyncSession,
) -> None:
    owner = await insert_user(session, "runs@example.com", "runsuser")
    busy_playbook = await _playbook_for(session, owner, "Busy")
    busy = await current_version(session, busy_playbook)
    quiet = await current_version(session, await _playbook_for(session, owner, "Quiet"))
    runs = SqlAlchemyRunRepository(session)

    await runs.add(_report(quiet, exit_code=0), Origin.anonymous("203.0.113.7", public=False))
    for attempt in range(RUNS_KEPT_PER_VERSION + 5):
        await runs.add(
            _report(busy, exit_code=attempt + 1), Origin.anonymous("203.0.113.7", public=False)
        )

    grouped = await session.execute(
        text("SELECT version_id, count(*) FROM version_runs GROUP BY version_id")
    )
    counts = {row[0]: row[1] for row in grouped.all()}
    newest = await runs.for_playbook(PlaybookId(UUID(busy_playbook)), limit=1)

    assert counts[busy.value] == RUNS_KEPT_PER_VERSION
    assert counts[quiet.value] == 1
    assert newest[0].exit_code == RUNS_KEPT_PER_VERSION + 5
