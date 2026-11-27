"""In-memory doubles for the playbook write paths, so the use-case tests exercise the rules
rather than SQL. They reproduce only the behaviours the use cases actually rely on: that a
lock filters soft-deleted rows, and that store_all reports nothing."""

from __future__ import annotations

from typing import TYPE_CHECKING

from src.app.application.common.ports.unit_of_work import UnitOfWork
from src.app.application.playbooks.services.insights import PlaybookInsights
from src.app.domain.catalog.listing import ListingRepository
from src.app.domain.playbooks.projections import PlaybookListing, VersionListing
from src.app.domain.playbooks.repositories.playbook_repository import PlaybookRepository
from src.app.domain.playbooks.repositories.pull_stats_repository import PullStatsRepository
from src.app.domain.playbooks.repositories.tag_repository import TagRepository
from src.app.domain.playbooks.repositories.version_repository import VersionRepository
from src.app.domain.steps.repositories.step_repository import StepRepository

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import datetime

    from src.app.application.common.ports.unit_of_work import AfterCommit
    from src.app.domain.playbooks.entities.playbook import Playbook
    from src.app.domain.playbooks.entities.playbook_version import PlaybookVersion
    from src.app.domain.playbooks.projections import PullStats, TagCount
    from src.app.domain.playbooks.repositories.playbook_repository import PlaybookFilter
    from src.app.domain.playbooks.value_objects.identifiers import PlaybookId, VersionId
    from src.app.domain.playbooks.value_objects.os_target import Visibility
    from src.app.domain.playbooks.value_objects.playbook_title import PlaybookTitle
    from src.app.domain.playbooks.value_objects.short_id import ShortId
    from src.app.domain.steps.entities.step import Step
    from src.app.domain.steps.services.step_factory import CanonicalStep
    from src.app.domain.steps.value_objects.step_hash import StepHash
    from src.app.domain.users.value_objects.user_id import UserId
    from src.app.domain.workspaces.value_objects import WorkspaceId


class FakeUnitOfWork(UnitOfWork):
    def __init__(self) -> None:
        self.callbacks: list[AfterCommit] = []
        self.commits = 0

    async def commit(self) -> None:
        self.commits += 1
        callbacks, self.callbacks = self.callbacks, []
        for callback in callbacks:
            await callback()

    async def rollback(self) -> None: ...

    def after_commit(self, callback: AfterCommit) -> None:
        self.callbacks.append(callback)


class FakeStepRepository(StepRepository):
    def __init__(self) -> None:
        self.stored: dict[str, CanonicalStep] = {}

    async def store_all(self, steps: Sequence[CanonicalStep]) -> None:
        for step in steps:
            self.stored.setdefault(step.hash_id.value, step)

    async def get_many(self, hashes: Sequence[StepHash]) -> dict[StepHash, Step]:
        raise NotImplementedError


class FakePlaybookRepository(PlaybookRepository):
    def __init__(self) -> None:
        self.rows: dict[str, Playbook] = {}
        self.versions: dict[str, list[PlaybookVersion]] = {}
        self.revoked: list[PlaybookId] = []
        self.updates = 0

    def seed(self, playbook: Playbook, version: PlaybookVersion) -> None:
        self.rows[str(playbook.id)] = playbook
        self.versions[str(playbook.id)] = [version]

    async def add(self, playbook: Playbook, version: PlaybookVersion) -> None:
        self.seed(playbook, version)

    def _active(self, playbook_id: PlaybookId) -> Playbook | None:
        found = self.rows.get(str(playbook_id))
        return found if found and found.is_active else None

    async def get(self, playbook_id: PlaybookId) -> Playbook | None:
        return self._active(playbook_id)

    async def short_id_taken(self, short_id: ShortId) -> bool:
        return any(row.short_id == short_id for row in self.rows.values()) or any(
            version.short_id == short_id
            for versions in self.versions.values()
            for version in versions
        )

    async def lock(self, playbook_id: PlaybookId) -> Playbook | None:
        # Deliberately not delegating to get(): a subclass that records calls would
        # otherwise see a read that the production code never makes.
        return self._active(playbook_id)

    async def list_in(
        self, workspace_id: WorkspaceId, limit: int, offset: int, matching: PlaybookFilter
    ) -> tuple[list[PlaybookListing], int]:
        owned = [
            row for row in self.rows.values() if row.workspace_id == workspace_id and row.is_active
        ]
        return [
            PlaybookListing(
                id=row.id.value,
                short_id=row.short_id.value,
                workspace_id=row.workspace_id.value,
                title=row.title.value,
                default_targets=tuple(row.targets),
                visibility=row.visibility.value,
                latest_link_enabled=row.latest_link_enabled,
                current_version=VersionListing(
                    id=row.current_version_id.value,
                    short_id="00000000",
                    version_number=1,
                    targets=tuple(row.targets),
                    step_count=0,
                    pullable=True,
                    revoked_at=None,
                    restored_from_version_id=None,
                    created_at=row.created_at,
                ),
                created_at=row.created_at,
                updated_at=row.updated_at,
            )
            for row in owned[offset : offset + limit]
        ], len(owned)

    async def move(self, playbook_id: PlaybookId, workspace_id: WorkspaceId, at: datetime) -> None:
        self.rows[str(playbook_id)].move_to(workspace_id, at)

    async def rename(self, playbook_id: PlaybookId, title: PlaybookTitle, at: datetime) -> None:
        playbook = self.rows[str(playbook_id)]
        playbook.rename(title, at)

    async def set_access(
        self,
        playbook_id: PlaybookId,
        *,
        visibility: Visibility | None,
        latest_link_enabled: bool | None,
        at: datetime,
    ) -> None:
        playbook = self.rows[str(playbook_id)]
        playbook.set_access(visibility=visibility, latest_link_enabled=latest_link_enabled, at=at)

    async def update(self, playbook: Playbook) -> None:
        self.updates += 1
        self.rows[str(playbook.id)] = playbook

    async def revoke_all_versions(self, playbook_id: PlaybookId, at: datetime) -> int:
        self.revoked.append(playbook_id)
        versions = self.versions.get(str(playbook_id), [])
        for version in versions:
            version.revoke(at)
        return len(versions)

    async def move_non_private(self, from_workspace: WorkspaceId, to_workspace: WorkspaceId) -> int:
        raise NotImplementedError

    async def delete_private_in(self, workspace_id: WorkspaceId) -> int:
        raise NotImplementedError

    async def reassign_author(self, from_user: UserId, to_user: UserId) -> int:
        raise NotImplementedError


class FakeVersionRepository(VersionRepository):
    def __init__(self, playbooks: FakePlaybookRepository) -> None:
        self._playbooks = playbooks

    async def add(self, version: PlaybookVersion) -> None:
        self._playbooks.versions.setdefault(str(version.playbook_id), []).append(version)

    async def get_current(self, playbook_id: PlaybookId) -> PlaybookVersion | None:
        playbook = self._playbooks.rows.get(str(playbook_id))
        if playbook is None:
            return None
        for version in self._playbooks.versions.get(str(playbook_id), []):
            if version.id == playbook.current_version_id:
                return version
        return None

    async def for_pull(self, version_id: VersionId) -> tuple[PlaybookVersion, Playbook] | None:
        for key, versions in self._playbooks.versions.items():
            for version in versions:
                if version.id == version_id:
                    return version, self._playbooks.rows[key]
        return None

    async def current_for_pull(
        self, playbook_id: PlaybookId
    ) -> tuple[PlaybookVersion, Playbook] | None:
        playbook = self._playbooks.rows.get(str(playbook_id))
        if playbook is None:
            return None
        return await self.for_pull(playbook.current_version_id)

    async def for_pull_by_short(self, short_id: ShortId) -> tuple[PlaybookVersion, Playbook] | None:
        for key, versions in self._playbooks.versions.items():
            for version in versions:
                if version.short_id == short_id:
                    return version, self._playbooks.rows[key]
        return None

    async def current_for_pull_by_short(
        self, short_id: ShortId
    ) -> tuple[PlaybookVersion, Playbook] | None:
        for playbook in self._playbooks.rows.values():
            if playbook.short_id == short_id:
                return await self.for_pull(playbook.current_version_id)
        return None

    async def get_with_playbook(
        self, version_id: VersionId
    ) -> tuple[PlaybookVersion, Playbook] | None:
        for key, versions in self._playbooks.versions.items():
            playbook = self._playbooks.rows[key]
            if not playbook.is_active:
                continue
            for version in versions:
                if version.id == version_id:
                    return version, playbook
        return None

    async def next_version_number(self, playbook_id: PlaybookId) -> int:
        versions = self._playbooks.versions.get(str(playbook_id), [])
        return max((version.version_number for version in versions), default=0) + 1

    async def list_for_playbook(
        self, playbook_id: PlaybookId, limit: int, offset: int
    ) -> tuple[list[VersionListing], int]:
        versions = self._playbooks.versions.get(str(playbook_id), [])
        return [
            VersionListing(
                id=version.id.value,
                short_id=version.short_id.value,
                version_number=version.version_number,
                targets=tuple(version.targets),
                step_count=len(version.steps),
                pullable=True,
                revoked_at=version.revoked_at,
                restored_from_version_id=None,
                created_at=version.created_at,
            )
            for version in versions[offset : offset + limit]
        ], len(versions)


class FakeTagRepository(TagRepository):
    def __init__(self) -> None:
        self.tags: dict[PlaybookId, tuple[str, ...]] = {}

    async def for_playbooks(self, ids: Sequence[PlaybookId]) -> dict[PlaybookId, tuple[str, ...]]:
        return {
            playbook_id: self.tags[playbook_id] for playbook_id in ids if playbook_id in self.tags
        }

    async def replace(self, playbook_id: PlaybookId, tags: Sequence[str]) -> None:
        self.tags[playbook_id] = tuple(tags)

    async def counts_in(self, workspace_id: WorkspaceId) -> list[TagCount]:
        return []


class FakePullStatsRepository(PullStatsRepository):
    async def for_versions(self, ids: Sequence[VersionId]) -> dict[VersionId, PullStats]:
        return {}

    async def for_playbooks(self, ids: Sequence[PlaybookId]) -> dict[PlaybookId, PullStats]:
        return {}


def no_insights(tags: FakeTagRepository | None = None) -> PlaybookInsights:
    return PlaybookInsights(tags or FakeTagRepository(), FakePullStatsRepository())


class InMemoryListings(ListingRepository):
    def __init__(self) -> None:
        self.listed: dict[PlaybookId, datetime] = {}

    async def listed_at(self, playbook_id: PlaybookId) -> datetime | None:
        return self.listed.get(playbook_id)

    async def list(self, playbook_id: PlaybookId, by: UserId, at: datetime) -> datetime:
        return self.listed.setdefault(playbook_id, at)

    async def unlist(self, playbook_id: PlaybookId) -> None:
        self.listed.pop(playbook_id, None)
