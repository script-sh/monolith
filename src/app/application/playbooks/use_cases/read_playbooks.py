"""The read-only paths. None of them takes a lock and none of them commits: the request scope
rolls their transaction back when it closes."""

from __future__ import annotations

from typing import TYPE_CHECKING

from src.app.application.common.policies.access_policy import Permission, assert_can
from src.app.application.playbooks.dto.playbook_dto import PageDTO, ScriptDTO, TagCountDTO
from src.app.application.playbooks.mappers.playbook_dto_mapper import (
    listing_to_summary,
    playbook_detail,
    playbook_listing_to_summary,
    version_to_dto,
)
from src.app.domain.playbooks.errors.playbook_errors import (
    PlaybookNotFoundError,
    VersionNotCompiledError,
    VersionNotFoundError,
)
from src.app.domain.playbooks.value_objects.identifiers import PlaybookId, VersionId

if TYPE_CHECKING:
    from src.app.application.common.policies.access_policy import Principal
    from src.app.application.playbooks.dto.playbook_dto import (
        PlaybookDetailDTO,
        PlaybookSummaryDTO,
        VersionDTO,
        VersionSummaryDTO,
    )
    from src.app.application.playbooks.services.insights import PlaybookInsights
    from src.app.domain.playbooks.entities.playbook_version import PlaybookVersion
    from src.app.domain.playbooks.repositories.compiled_script_repository import (
        CompiledScriptRepository,
    )
    from src.app.domain.playbooks.repositories.playbook_repository import (
        PlaybookFilter,
        PlaybookRepository,
    )
    from src.app.domain.playbooks.repositories.tag_repository import TagRepository
    from src.app.domain.playbooks.repositories.version_repository import VersionRepository
    from src.app.domain.steps.repositories.step_repository import StepRepository
    from src.app.domain.steps.services.canonical_json import JsonValue
    from src.app.domain.steps.value_objects.step_hash import StepHash
    from src.app.domain.workspaces.value_objects import WorkspaceId


async def _payloads(
    steps: StepRepository, version: PlaybookVersion
) -> dict[StepHash, dict[str, JsonValue]]:
    """One query for every step in the version, never one per step."""
    stored = await steps.get_many([step.step_hash for step in version.steps])
    return {step_hash: dict(step.payload) for step_hash, step in stored.items()}


class ListPlaybooks:
    """One workspace at a time, the caller's personal one when none is named. Whether the
    caller may see that workspace goes through the policy; which rows are in it is a filter
    in the query."""

    def __init__(self, playbooks: PlaybookRepository, insights: PlaybookInsights) -> None:
        self._playbooks = playbooks
        self._insights = insights

    async def execute(
        self,
        actor: Principal,
        limit: int,
        offset: int,
        matching: PlaybookFilter,
        workspace_id: WorkspaceId | None = None,
    ) -> PageDTO[PlaybookSummaryDTO]:
        scope = workspace_id or actor.personal_workspace_id
        assert_can(actor, scope, Permission.VIEW)
        listings, total = await self._playbooks.list_in(scope, limit, offset, matching)
        insights = await self._insights.for_playbooks(
            [PlaybookId(listing.id) for listing in listings]
        )
        current_pulls = await self._insights.for_versions(
            [VersionId(listing.current_version.id) for listing in listings]
        )
        return PageDTO(
            items=tuple(
                playbook_listing_to_summary(
                    listing,
                    insight=insights[PlaybookId(listing.id)],
                    current_pulls=current_pulls[VersionId(listing.current_version.id)],
                )
                for listing in listings
            ),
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
        insights: PlaybookInsights,
    ) -> None:
        self._playbooks = playbooks
        self._versions = versions
        self._steps = steps
        self._compiled = compiled
        self._insights = insights

    async def execute(self, actor: Principal, playbook_id: PlaybookId) -> PlaybookDetailDTO:
        playbook = await self._playbooks.get(playbook_id)
        if playbook is None:
            raise PlaybookNotFoundError
        assert_can(actor, playbook.workspace_id, Permission.VIEW)

        version = await self._versions.get_current(playbook_id)
        if version is None:
            # Structurally impossible: current_version_id is NOT NULL behind a foreign key.
            raise PlaybookNotFoundError
        return playbook_detail(
            playbook,
            version,
            await _payloads(self._steps, version),
            # One row by primary key, not a query per row: there is exactly one.
            pullable=version.id in await self._compiled.exists_for([version.id]),
            insight=await self._insights.for_playbook(playbook_id),
            current_pulls=await self._insights.for_version(version.id),
        )


class ListVersions:
    def __init__(
        self,
        playbooks: PlaybookRepository,
        versions: VersionRepository,
        insights: PlaybookInsights,
    ) -> None:
        self._playbooks = playbooks
        self._versions = versions
        self._insights = insights

    async def execute(
        self, actor: Principal, playbook_id: PlaybookId, limit: int, offset: int
    ) -> PageDTO[VersionSummaryDTO]:
        playbook = await self._playbooks.get(playbook_id)
        if playbook is None:
            raise PlaybookNotFoundError
        assert_can(actor, playbook.workspace_id, Permission.VIEW)

        listings, total = await self._versions.list_for_playbook(playbook_id, limit, offset)
        pulls = await self._insights.for_versions([VersionId(listing.id) for listing in listings])
        return PageDTO(
            items=tuple(
                listing_to_summary(listing, pulls=pulls[VersionId(listing.id)])
                for listing in listings
            ),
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
        insights: PlaybookInsights,
    ) -> None:
        self._versions = versions
        self._steps = steps
        self._compiled = compiled
        self._insights = insights

    async def execute(self, actor: Principal, version_id: VersionId) -> VersionDTO:
        return (await self.scoped(actor, version_id))[0]

    async def scoped(
        self, actor: Principal, version_id: VersionId
    ) -> tuple[VersionDTO, WorkspaceId]:
        found = await self._versions.get_with_playbook(version_id)
        if found is None:
            # Also the answer when the owning playbook is soft-deleted, so the policy never
            # runs for that case and a prober learns nothing from the difference.
            raise VersionNotFoundError
        version, playbook = found
        assert_can(actor, playbook.workspace_id, Permission.VIEW)
        return await self.dto_of(version), playbook.workspace_id

    async def dto_of(self, version: PlaybookVersion) -> VersionDTO:
        return version_to_dto(
            version,
            await _payloads(self._steps, version),
            pullable=version.id in await self._compiled.exists_for([version.id]),
            pulls=await self._insights.for_version(version.id),
        )


class GetVersionScript:
    """The exact bytes /pull serves, shown to their owner before anybody pipes them into a
    shell. Owner-only: it is the same content a public link serves, but a private playbook's
    script is not, and one policy for both is simpler than two.

    A revoked version stays readable, as its history does - the owner may need to see what a
    link that died used to run.
    """

    def __init__(self, versions: VersionRepository, compiled: CompiledScriptRepository) -> None:
        self._versions = versions
        self._compiled = compiled

    async def execute(self, actor: Principal, version_id: VersionId) -> ScriptDTO:
        found = await self._versions.get_with_playbook(version_id)
        if found is None:
            raise VersionNotFoundError
        _, playbook = found
        assert_can(actor, playbook.workspace_id, Permission.VIEW)

        compiled = await self._compiled.get(version_id)
        if compiled is None:
            raise VersionNotCompiledError
        return ScriptDTO(
            script=compiled.script,
            content_hash=compiled.content_hash,
            byte_size=compiled.byte_size,
            compiler_version=compiled.compiler_version,
            gate_version=compiled.gate_version,
            created_at=compiled.created_at,
        )


class ListTags:
    """One workspace at a time, like `ListPlaybooks`."""

    def __init__(self, tags: TagRepository) -> None:
        self._tags = tags

    async def execute(
        self, actor: Principal, workspace_id: WorkspaceId | None = None
    ) -> list[TagCountDTO]:
        scope = workspace_id or actor.personal_workspace_id
        assert_can(actor, scope, Permission.VIEW)
        return [
            TagCountDTO(tag=row.tag, count=row.count) for row in await self._tags.counts_in(scope)
        ]
