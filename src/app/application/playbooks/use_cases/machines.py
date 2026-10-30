"""Which servers run a playbook, and how it went for each (`MACHINES_SPEC.md` M16, M17).

**View**, like run history: it shows the same addresses that list already does, grouped.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from src.app.application.common.policies.access_policy import Permission, assert_can
from src.app.domain.playbooks.errors.playbook_errors import PlaybookNotFoundError
from src.app.domain.playbooks.repositories.machine_activity_repository import AUDIT_RETENTION

if TYPE_CHECKING:
    from src.app.application.common.policies.access_policy import Principal
    from src.app.domain.playbooks.repositories.machine_activity_repository import (
        Machine,
        MachineActivityRepository,
        TimelineEntry,
    )
    from src.app.domain.playbooks.repositories.playbook_repository import PlaybookRepository
    from src.app.domain.playbooks.value_objects.identifiers import PlaybookId


class _Viewing:
    def __init__(self, playbooks: PlaybookRepository, activity: MachineActivityRepository) -> None:
        self._playbooks = playbooks
        self._activity = activity

    async def _check(self, actor: Principal, playbook_id: PlaybookId) -> None:
        playbook = await self._playbooks.get(playbook_id)
        if playbook is None:
            raise PlaybookNotFoundError
        assert_can(actor, playbook.workspace_id, Permission.VIEW)


class ListMachines(_Viewing):
    async def execute(self, actor: Principal, playbook_id: PlaybookId) -> list[Machine]:
        await self._check(actor, playbook_id)
        return await self._activity.machines(playbook_id, datetime.now(UTC) - AUDIT_RETENTION)


class MachineTimeline(_Viewing):
    async def execute(
        self, actor: Principal, playbook_id: PlaybookId, key: str
    ) -> list[TimelineEntry]:
        await self._check(actor, playbook_id)
        return await self._activity.timeline(playbook_id, key, datetime.now(UTC) - AUDIT_RETENTION)
