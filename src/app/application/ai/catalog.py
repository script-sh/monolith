from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final

from src.app.application.ai.catalog_task import RefreshCatalogTask, enqueue_refresh
from src.app.application.ai.providers import (
    AiProvidersDisabledError,
    ProviderNotFoundError,
    open_key,
)
from src.app.application.common.policies.access_policy import Permission, assert_can
from src.app.application.common.ports.ai_models import CatalogUnsupportedError, ProviderError
from src.app.application.common.ports.rate_limiter import RateLimiterUnavailableError
from src.app.application.common.ports.task_queue import PermanentTaskError, Task
from src.app.application.common.tasks import Registration, TaskPolicy
from src.app.core.errors.base import TooManyRequestsError
from src.app.domain.ai.catalog import MISSING_KEPT_DAYS, CatalogOutcome, Listing
from src.app.domain.ai.price_table import with_table_price
from src.app.domain.ai.providers import ProviderFailure, ProviderScope
from src.app.domain.workspaces.activity import Action
from src.app.domain.workspaces.organizations import OrganizationId
from src.app.domain.workspaces.value_objects import WorkspaceId

if TYPE_CHECKING:
    import uuid
    from decimal import Decimal

    from src.app.application.common.policies.access_policy import Principal
    from src.app.application.common.ports.ai_models import ModelCatalogSource
    from src.app.application.common.ports.rate_limiter import RateLimiter
    from src.app.application.common.ports.secret_box import SecretBox
    from src.app.application.common.ports.task_queue import TaskQueue
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.domain.ai.catalog import CatalogEntry, CatalogState, ModelCatalogRepository
    from src.app.domain.ai.providers import Provider, ProviderRepository
    from src.app.domain.workspaces.activity import ActivityLog

REFRESHES_PER_MINUTE: Final = 1
STALE_AFTER: Final = timedelta(hours=20)


class CatalogRefreshLimitError(TooManyRequestsError):
    code = "ai_catalog_rate_limited"

    def __init__(self, retry_after_seconds: int) -> None:
        super().__init__(
            "This provider's models were refreshed a moment ago; try again shortly.",
            retry_after_seconds,
        )


class RefreshCatalog:
    def __init__(
        self,
        providers: ProviderRepository,
        catalog: ModelCatalogRepository,
        source: ModelCatalogSource,
        box: SecretBox,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._providers = providers
        self._catalog = catalog
        self._source = source
        self._box = box
        self._unit_of_work = unit_of_work

    async def execute(self, task: RefreshCatalogTask) -> None:
        if task.organization_id is not None:
            provider = await self._providers.get_in(
                ProviderScope.of_organization(OrganizationId(task.organization_id)),
                task.provider_id,
            )
        else:
            assert task.workspace_id is not None
            provider = await self._providers.get(WorkspaceId(task.workspace_id), task.provider_id)
        if provider is None or provider.disabled_at is not None:
            await self._unit_of_work.rollback()
            return
        try:
            key = open_key(self._box, provider)
        except AiProvidersDisabledError:
            await self._unit_of_work.rollback()
            return
        await self._unit_of_work.rollback()
        try:
            listing = await self._source.list(provider.kind, provider.endpoint, key)
        except CatalogUnsupportedError:
            await self._settle(provider, CatalogOutcome.UNSUPPORTED)
            return
        except ProviderError as failure:
            if failure.reason is not ProviderFailure.INVALID_KEY:
                raise
            await self._settle(provider, CatalogOutcome.INVALID_KEY, failure.reason)
            return
        priced = Listing(
            tuple(with_table_price(provider.kind, listed) for listed in listing.models),
            listing.complete,
        )
        await self._catalog.replace(provider.id, priced, datetime.now(UTC))
        await self._unit_of_work.commit()

    async def _settle(
        self,
        provider: Provider,
        outcome: CatalogOutcome,
        failure: ProviderFailure | None = None,
    ) -> None:
        now = datetime.now(UTC)
        await self._catalog.record(provider.id, outcome, False, now)
        if failure is not None:
            await self._providers.record_failure(provider.id, failure, now)
        await self._unit_of_work.commit()


class RefreshCatalogHandler:
    def __init__(self, refresh: RefreshCatalog) -> None:
        self._refresh = refresh

    async def handle(self, task: Task) -> None:
        if not isinstance(task, RefreshCatalogTask):
            raise PermanentTaskError(task.kind)
        await self._refresh.execute(task)


REFRESH_CATALOG: Final = Registration(RefreshCatalogTask, RefreshCatalogHandler, TaskPolicy())


class RequestCatalogRefresh:
    def __init__(
        self,
        providers: ProviderRepository,
        queue: TaskQueue,
        limiter: RateLimiter,
        activity: ActivityLog,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._providers = providers
        self._queue = queue
        self._limiter = limiter
        self._activity = activity
        self._unit_of_work = unit_of_work

    async def execute(
        self, actor: Principal, workspace_id: WorkspaceId, provider_id: uuid.UUID
    ) -> None:
        assert_can(actor, workspace_id, Permission.MANAGE)
        provider = await self._providers.get(workspace_id, provider_id)
        if provider is None:
            raise ProviderNotFoundError
        try:
            decision = await self._limiter.consume(
                f"ai:catalog:{provider_id}", limit=REFRESHES_PER_MINUTE, window_seconds=60
            )
        except RateLimiterUnavailableError:
            raise CatalogRefreshLimitError(60) from None
        if not decision.allowed:
            raise CatalogRefreshLimitError(decision.retry_after_seconds)
        await enqueue_refresh(self._queue, provider.id, workspace_id=workspace_id.value)
        await self._activity.record(
            workspace_id,
            actor.user_id,
            Action.AI_CATALOG_REFRESH_REQUESTED,
            {"provider_id": str(provider_id)},
            datetime.now(UTC),
        )
        await self._unit_of_work.commit()


@dataclass(frozen=True, slots=True)
class CatalogModelDTO:
    model: str
    name: str | None
    context_window: int | None
    max_output_tokens: int | None
    input_usd_per_mtok: Decimal | None
    output_usd_per_mtok: Decimal | None
    price_source: str | None
    tool_calling: bool | None
    effort: bool | None
    forced_tools: bool | None
    image_input: bool | None
    missing: bool
    last_seen_at: datetime


@dataclass(frozen=True, slots=True)
class CatalogDTO:
    provider_id: uuid.UUID
    refreshed_at: datetime | None
    outcome: str | None
    complete: bool
    models: list[CatalogModelDTO]


def _model(entry: CatalogEntry) -> CatalogModelDTO:
    listed = entry.listed
    return CatalogModelDTO(
        model=listed.model,
        name=listed.name,
        context_window=listed.context_window,
        max_output_tokens=listed.max_output_tokens,
        input_usd_per_mtok=listed.input_usd_per_mtok,
        output_usd_per_mtok=listed.output_usd_per_mtok,
        price_source=None if listed.price_source is None else listed.price_source.value,
        tool_calling=listed.tool_calling,
        effort=listed.effort,
        forced_tools=listed.forced_tools,
        image_input=listed.image_input,
        missing=entry.missing_since is not None,
        last_seen_at=entry.last_seen_at,
    )


def catalog_dto(
    provider_id: uuid.UUID, state: CatalogState, entries: list[CatalogEntry]
) -> CatalogDTO:
    return CatalogDTO(
        provider_id=provider_id,
        refreshed_at=state.refreshed_at,
        outcome=None if state.outcome is None else state.outcome.value,
        complete=state.complete,
        models=[_model(entry) for entry in entries],
    )


class BrowseCatalog:
    def __init__(self, providers: ProviderRepository, catalog: ModelCatalogRepository) -> None:
        self._providers = providers
        self._catalog = catalog

    async def execute(
        self, actor: Principal, workspace_id: WorkspaceId, provider_id: uuid.UUID
    ) -> CatalogDTO:
        assert_can(actor, workspace_id, Permission.MANAGE)
        provider = await self._providers.get(workspace_id, provider_id)
        state = None if provider is None else await self._catalog.state(provider_id)
        if provider is None or state is None:
            raise ProviderNotFoundError
        return catalog_dto(provider_id, state, await self._catalog.for_provider(provider_id))


@dataclass(frozen=True, slots=True)
class StaleSweep:
    enqueued: int
    pruned: int


class RefreshStaleCatalogs:
    def __init__(
        self,
        catalog: ModelCatalogRepository,
        queue: TaskQueue,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._catalog = catalog
        self._queue = queue
        self._unit_of_work = unit_of_work

    async def execute(self) -> StaleSweep:
        now = datetime.now(UTC)
        stale = await self._catalog.stale(now - STALE_AFTER)
        for found in stale:
            await enqueue_refresh(
                self._queue,
                found.provider_id,
                workspace_id=found.workspace_id,
                organization_id=found.organization_id,
            )
        pruned = await self._catalog.prune(now - timedelta(days=MISSING_KEPT_DAYS))
        await self._unit_of_work.commit()
        return StaleSweep(enqueued=len(stale), pruned=pruned)
