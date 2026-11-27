"""`GET /short-ids/{short_id}`: which playbook or version a short id names, for a member.

The CLI's resolve (`scriptsh run <short>`): a playbook's short id follows its latest link, which
is off by default, so a person running their own playbook by it needs its current version the way
`scriptsh run <playbook uuid>` already gets it. Unlike the uuid reads, a playbook the caller
cannot view answers the same 404 as no playbook at all: a short id is handed around like a link,
and a 403 would confirm that one is live.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from src.app.application.common.policies.access_policy import Permission, can
from src.app.domain.playbooks.errors.playbook_errors import ShortIdNotFoundError

if TYPE_CHECKING:
    from uuid import UUID

    from src.app.application.common.policies.access_policy import Principal
    from src.app.domain.playbooks.repositories.version_repository import VersionRepository
    from src.app.domain.playbooks.value_objects.short_id import ShortId


@dataclass(frozen=True, slots=True)
class ShortIdTarget:
    short_id: str
    playbook_id: UUID
    version_id: UUID | None


class ResolveShortId:
    def __init__(self, versions: VersionRepository) -> None:
        self._versions = versions

    async def execute(self, actor: Principal, short_id: ShortId) -> ShortIdTarget:
        pinned = await self._versions.for_pull_by_short(short_id)
        found = pinned or await self._versions.current_for_pull_by_short(short_id)
        if found is None:
            raise ShortIdNotFoundError
        version, playbook = found
        if not playbook.is_active or not can(actor, playbook.workspace_id, Permission.VIEW):
            raise ShortIdNotFoundError
        return ShortIdTarget(
            short_id=short_id.value,
            playbook_id=playbook.id.value,
            version_id=None if pinned is None else version.id.value,
        )
