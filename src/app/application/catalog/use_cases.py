"""The public catalog (`CATALOG_SPEC.md`)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from src.app.application.common.policies.access_policy import Permission, assert_can
from src.app.application.playbooks.mappers.playbook_dto_mapper import variables_of
from src.app.domain.catalog.listing import CatalogEntryNotFoundError, ListingRequiresPublicError
from src.app.domain.playbooks.errors.playbook_errors import PlaybookNotFoundError
from src.app.domain.playbooks.value_objects.analysis import AnalysisStatus
from src.app.domain.playbooks.value_objects.identifiers import VersionId

if TYPE_CHECKING:
    from collections.abc import Mapping
    from uuid import UUID

    from src.app.application.common.policies.access_policy import Principal
    from src.app.application.common.ports.catalog_reader import (
        CatalogItem,
        CatalogQuery,
        CatalogReader,
    )
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.application.playbooks.services.pull_throttle import CatalogThrottle
    from src.app.domain.catalog.listing import ListingRepository
    from src.app.domain.playbooks.entities.playbook import Playbook
    from src.app.domain.playbooks.repositories.analysis_repository import AnalysisRepository
    from src.app.domain.playbooks.repositories.playbook_repository import PlaybookRepository
    from src.app.domain.playbooks.repositories.version_repository import VersionRepository
    from src.app.domain.playbooks.value_objects.identifiers import PlaybookId
    from src.app.domain.steps.repositories.step_repository import StepRepository
    from src.app.domain.steps.services.canonical_json import JsonValue


@dataclass(frozen=True, slots=True)
class ListingDTO:
    listed: bool
    listed_at: datetime | None


@dataclass(frozen=True, slots=True)
class CatalogStepDTO:
    index: int
    hash_id: str
    payload: Mapping[str, JsonValue]
    context: Mapping[str, object]


@dataclass(frozen=True, slots=True)
class CatalogReviewDTO:
    verdict: str
    risk_score: int | None
    summary: str | None


@dataclass(frozen=True, slots=True)
class CatalogDetailDTO:
    item: CatalogItem
    steps: tuple[CatalogStepDTO, ...]
    required_variables: tuple[str, ...]
    review: CatalogReviewDTO | None


class ManageListing:
    """L1, L2: admin and up, and only a public playbook."""

    def __init__(
        self,
        playbooks: PlaybookRepository,
        listings: ListingRepository,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._playbooks = playbooks
        self._listings = listings
        self._unit_of_work = unit_of_work

    async def read(self, actor: Principal, playbook_id: PlaybookId) -> ListingDTO:
        await self._playbook(actor, playbook_id, Permission.VIEW)
        listed_at = await self._listings.listed_at(playbook_id)
        return ListingDTO(listed=listed_at is not None, listed_at=listed_at)

    async def list(self, actor: Principal, playbook_id: PlaybookId) -> ListingDTO:
        playbook = await self._playbook(actor, playbook_id, Permission.MANAGE)
        if not playbook.is_public:
            raise ListingRequiresPublicError
        listed_at = await self._listings.list(playbook_id, actor.user_id, datetime.now(UTC))
        await self._unit_of_work.commit()
        return ListingDTO(listed=True, listed_at=listed_at)

    async def unlist(self, actor: Principal, playbook_id: PlaybookId) -> None:
        await self._playbook(actor, playbook_id, Permission.MANAGE)
        await self._listings.unlist(playbook_id)
        await self._unit_of_work.commit()

    async def _playbook(
        self, actor: Principal, playbook_id: PlaybookId, permission: Permission
    ) -> Playbook:
        playbook = await self._playbooks.get(playbook_id)
        if playbook is None:
            raise PlaybookNotFoundError
        assert_can(actor, playbook.workspace_id, permission)
        return playbook


class BrowseCatalog:
    def __init__(self, reader: CatalogReader, throttle: CatalogThrottle) -> None:
        self._reader = reader
        self._throttle = throttle

    async def execute(
        self, query: CatalogQuery, *, client_ip: str | None
    ) -> tuple[list[CatalogItem], int]:
        await self._throttle.check(client_ip=client_ip)
        return await self._reader.search(query, datetime.now(UTC))


class ReadCatalogEntry:
    """L6: the steps as stored, the variables they need, and a completed advisory review."""

    def __init__(
        self,
        reader: CatalogReader,
        versions: VersionRepository,
        steps: StepRepository,
        analyses: AnalysisRepository,
        throttle: CatalogThrottle,
    ) -> None:
        self._reader = reader
        self._versions = versions
        self._steps = steps
        self._analyses = analyses
        self._throttle = throttle

    async def execute(self, playbook_id: UUID, *, client_ip: str | None) -> CatalogDetailDTO:
        await self._throttle.check(client_ip=client_ip)
        item = await self._reader.item(playbook_id, datetime.now(UTC))
        if item is None:
            raise CatalogEntryNotFoundError
        found = await self._versions.get_with_playbook(VersionId(item.version_id))
        if found is None:
            raise CatalogEntryNotFoundError
        version, _ = found
        stored = await self._steps.get_many([step.step_hash for step in version.steps])
        payloads = {step_hash: dict(step.payload) for step_hash, step in stored.items()}
        analysis = await self._analyses.get(version.id)
        review = (
            CatalogReviewDTO(
                verdict=analysis.verdict.value,
                risk_score=analysis.risk_score,
                summary=analysis.summary,
            )
            if analysis is not None
            and analysis.status is AnalysisStatus.COMPLETED
            and analysis.verdict is not None
            else None
        )
        return CatalogDetailDTO(
            item=item,
            steps=tuple(
                CatalogStepDTO(
                    index=step.index,
                    hash_id=step.step_hash.value,
                    payload=payloads[step.step_hash],
                    context=step.context.to_json(),
                )
                for step in version.steps
            ),
            required_variables=variables_of(version, payloads),
            review=review,
        )
