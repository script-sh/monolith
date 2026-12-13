from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import delete, or_, select, update
from sqlalchemy.dialects.postgresql import insert

from src.app.domain.ai.catalog import (
    CatalogEntry,
    CatalogOutcome,
    CatalogState,
    EffortStyle,
    ListedModel,
    ModelCatalogRepository,
    PriceSource,
    StaleProvider,
)
from src.app.infrastructure.persistence.sqlalchemy.models.ai_model import (
    AiModelCatalogModel,
    AiProviderModel,
)
from src.app.infrastructure.persistence.sqlalchemy.models.organization_model import (
    OrganizationModel,
)

if TYPE_CHECKING:
    import uuid
    from datetime import datetime

    from sqlalchemy.ext.asyncio import AsyncSession

    from src.app.domain.ai.catalog import Listing

_LISTED_COLUMNS = (
    "name",
    "context_window",
    "max_output_tokens",
    "input_usd_per_mtok",
    "output_usd_per_mtok",
    "price_source",
    "price_table_version",
    "tool_calling",
    "effort",
    "effort_style",
    "forced_tools",
    "image_input",
)


def listed_of(row: AiModelCatalogModel) -> ListedModel:
    return ListedModel(
        model=row.model,
        name=row.name,
        context_window=row.context_window,
        max_output_tokens=row.max_output_tokens,
        input_usd_per_mtok=row.input_usd_per_mtok,
        output_usd_per_mtok=row.output_usd_per_mtok,
        price_source=None if row.price_source is None else PriceSource(row.price_source),
        price_table_version=row.price_table_version,
        tool_calling=row.tool_calling,
        effort=row.effort,
        effort_style=None if row.effort_style is None else EffortStyle(row.effort_style),
        forced_tools=row.forced_tools,
        image_input=row.image_input,
    )


def _values(listed: ListedModel) -> dict[str, Any]:
    return {
        "name": listed.name,
        "context_window": listed.context_window,
        "max_output_tokens": listed.max_output_tokens,
        "input_usd_per_mtok": listed.input_usd_per_mtok,
        "output_usd_per_mtok": listed.output_usd_per_mtok,
        "price_source": None if listed.price_source is None else listed.price_source.value,
        "price_table_version": listed.price_table_version,
        "tool_calling": listed.tool_calling,
        "effort": listed.effort,
        "effort_style": None if listed.effort_style is None else listed.effort_style.value,
        "forced_tools": listed.forced_tools,
        "image_input": listed.image_input,
    }


def entry_of(row: AiModelCatalogModel) -> CatalogEntry:
    return CatalogEntry(
        provider_id=row.provider_id,
        listed=listed_of(row),
        first_seen_at=row.first_seen_at,
        last_seen_at=row.last_seen_at,
        missing_since=row.missing_since,
    )


class SqlAlchemyModelCatalogRepository(ModelCatalogRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def for_provider(self, provider_id: uuid.UUID) -> list[CatalogEntry]:
        rows = await self._session.scalars(
            select(AiModelCatalogModel)
            .where(AiModelCatalogModel.provider_id == provider_id)
            .order_by(AiModelCatalogModel.model)
        )
        return [entry_of(row) for row in rows]

    async def entry(self, provider_id: uuid.UUID, model: str) -> CatalogEntry | None:
        row = await self._session.scalar(
            select(AiModelCatalogModel).where(
                AiModelCatalogModel.provider_id == provider_id, AiModelCatalogModel.model == model
            )
        )
        return None if row is None else entry_of(row)

    async def state(self, provider_id: uuid.UUID) -> CatalogState | None:
        row = (
            await self._session.execute(
                select(
                    AiProviderModel.catalog_refreshed_at,
                    AiProviderModel.catalog_outcome,
                    AiProviderModel.catalog_complete,
                ).where(AiProviderModel.id == provider_id)
            )
        ).one_or_none()
        if row is None:
            return None
        return CatalogState(
            refreshed_at=row.catalog_refreshed_at,
            outcome=None if row.catalog_outcome is None else CatalogOutcome(row.catalog_outcome),
            complete=row.catalog_complete,
        )

    async def replace(self, provider_id: uuid.UUID, listing: Listing, at: datetime) -> None:
        if listing.models:
            rows = [
                {
                    "provider_id": provider_id,
                    "model": listed.model,
                    "first_seen_at": at,
                    "last_seen_at": at,
                    "missing_since": None,
                    **_values(listed),
                }
                for listed in listing.models
            ]
            statement = insert(AiModelCatalogModel).values(rows)
            refreshed = {column: statement.excluded[column] for column in _LISTED_COLUMNS}
            await self._session.execute(
                statement.on_conflict_do_update(
                    index_elements=["provider_id", "model"],
                    set_={**refreshed, "last_seen_at": at, "missing_since": None},
                )
            )
        if listing.complete:
            listed_ids = [listed.model for listed in listing.models]
            await self._session.execute(
                update(AiModelCatalogModel)
                .where(
                    AiModelCatalogModel.provider_id == provider_id,
                    AiModelCatalogModel.missing_since.is_(None),
                    AiModelCatalogModel.model.not_in(listed_ids),
                )
                .values(missing_since=at)
            )
        await self.record(provider_id, CatalogOutcome.OK, listing.complete, at)

    async def record(
        self, provider_id: uuid.UUID, outcome: CatalogOutcome, complete: bool, at: datetime
    ) -> None:
        await self._session.execute(
            update(AiProviderModel)
            .where(AiProviderModel.id == provider_id)
            .values(
                catalog_refreshed_at=at, catalog_outcome=outcome.value, catalog_complete=complete
            )
        )

    async def prune(self, before: datetime) -> int:
        result = await self._session.execute(
            delete(AiModelCatalogModel)
            .where(
                AiModelCatalogModel.missing_since.is_not(None),
                AiModelCatalogModel.missing_since < before,
            )
            .returning(AiModelCatalogModel.model)
        )
        return len(result.all())

    async def stale(self, before: datetime) -> list[StaleProvider]:
        rows = await self._session.execute(
            select(
                AiProviderModel.id, AiProviderModel.workspace_id, AiProviderModel.organization_id
            )
            .outerjoin(OrganizationModel, OrganizationModel.id == AiProviderModel.organization_id)
            .where(
                AiProviderModel.disabled_at.is_(None),
                or_(
                    AiProviderModel.organization_id.is_(None),
                    OrganizationModel.deleted_at.is_(None),
                ),
                or_(
                    AiProviderModel.catalog_refreshed_at.is_(None),
                    AiProviderModel.catalog_refreshed_at < before,
                ),
            )
        )
        return [StaleProvider(row.id, row.workspace_id, row.organization_id) for row in rows]
