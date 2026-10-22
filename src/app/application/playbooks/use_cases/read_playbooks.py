"""The read-only paths. None of them takes a lock and none of them commits: the request scope
rolls their transaction back when it closes."""

from __future__ import annotations

from typing import TYPE_CHECKING

from src.app.application.common.policies.access_policy import assert_can_access
from src.app.application.playbooks.dto.playbook_dto import PageDTO
from src.app.application.playbooks.mappers.playbook_dto_mapper import (
    listing_to_summary,
    playbook_detail,
    playbook_listing_to_summary,
    version_to_dto,
)
from src.app.domain.playbooks.errors.playbook_errors import (
    PlaybookNotFoundError,
    VersionNotFoundError,
)

if TYPE_CHECKING:
    from src.app.application.playbooks.dto.playbook_dto import (
        PlaybookDetailDTO,
        PlaybookSummaryDTO,
        VersionDTO,
        VersionSummaryDTO,
    )
    from src.app.domain.playbooks.entities.playbook_version import PlaybookVersion
    from src.app.domain.playbooks.repositories.compiled_script_repository import (
        CompiledScriptRepository,
    )
    from src.app.domain.playbooks.repositories.playbook_repository import PlaybookRepository
    from src.app.domain.playbooks.repositories.version_repository import VersionRepository
    from src.app.domain.playbooks.value_objects.identifiers import PlaybookId, VersionId
    from src.app.domain.steps.repositories.step_repository import StepRepository
    from src.app.domain.steps.services.canonical_json import JsonValue
    from src.app.domain.steps.value_objects.step_hash import StepHash
    from src.app.domain.users.value_objects.user_id import UserId


async def _payloads(
    steps: StepRepository, version: PlaybookVersion
) -> dict[StepHash, dict[str, JsonValue]]:
    """One query for every step in the version, never one per step."""
    stored = await steps.get_many([step.step_hash for step in version.steps])
    return {step_hash: dict(step.payload) for step_hash, step in stored.items()}


class ListPlaybooks:
    """Scoped by owner in the query. That is a filter on a listing, not an access decision -
    there is no deny branch to route through the policy, and turning it into one would mean
    loading everybody's playbooks and discarding most of them in Python."""

    def __init__(self, playbooks: PlaybookRepository) -> None:
        self._playbooks = playbooks

    async def execute(self, actor: UserId, limit: int, offset: int) -> PageDTO[PlaybookSummaryDTO]:
        listings, total = await self._playbooks.list_for_owner(actor, limit, offset)
        return PageDTO(
            items=tuple(playbook_listing_to_summary(listing) for listing in listings),
            total=total,
            limit=limit,
            offset=offset,
        )


class GetPlaybook:
    """Returns the playbook together with its current version's steps, so opening an editor
    is one request rather than two."""

    def __init__(
        self,
        playbooks: PlaybookRepository,
        versions: VersionRepository,
        steps: StepRepository,
        compiled: CompiledScriptRepository,
    ) -> None:
        self._playbooks = playbooks
        self._versions = versions
        self._steps = steps
        self._compiled = compiled

    async def execute(self, actor: UserId, playbook_id: PlaybookId) -> PlaybookDetailDTO:
        playbook = await self._playbooks.get(playbook_id)
        if playbook is None:
            raise PlaybookNotFoundError
        assert_can_access(actor, playbook)

        version = await self._versions.get_current(playbook_id)
        if version is None:
            # Structurally impossible: current_version_id is NOT NULL behind a foreign key.
            raise PlaybookNotFoundError
        return playbook_detail(
            playbook,
            version,
            await _payloads(self._steps, version),
            # One row by primary key, not a query per row: there is exactly one.
            pullable=await self._compiled.get(version.id) is not None,
        )


class ListVersions:
    def __init__(self, playbooks: PlaybookRepository, versions: VersionRepository) -> None:
        self._playbooks = playbooks
        self._versions = versions

    async def execute(
        self, actor: UserId, playbook_id: PlaybookId, limit: int, offset: int
    ) -> PageDTO[VersionSummaryDTO]:
        playbook = await self._playbooks.get(playbook_id)
        if playbook is None:
            raise PlaybookNotFoundError
        assert_can_access(actor, playbook)

        listings, total = await self._versions.list_for_playbook(playbook_id, limit, offset)
        return PageDTO(
            items=tuple(listing_to_summary(listing) for listing in listings),
            total=total,
            limit=limit,
            offset=offset,
        )


class GetVersion:
    """Addressed by its own id, the way the pull URL will address it - but owner-only, which
    the pull endpoint will not be. The two share an id and nothing else."""

    def __init__(
        self,
        versions: VersionRepository,
        steps: StepRepository,
        compiled: CompiledScriptRepository,
    ) -> None:
        self._versions = versions
        self._steps = steps
        self._compiled = compiled

    async def execute(self, actor: UserId, version_id: VersionId) -> VersionDTO:
        found = await self._versions.get_with_playbook(version_id)
        if found is None:
            # Also the answer when the owning playbook is soft-deleted, so the policy never
            # runs for that case and a prober learns nothing from the difference.
            raise VersionNotFoundError
        version, playbook = found
        assert_can_access(actor, playbook)
        return version_to_dto(
            version,
            await _payloads(self._steps, version),
            pullable=await self._compiled.get(version.id) is not None,
        )
