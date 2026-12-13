from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import and_, delete, func, select, update
from sqlalchemy.dialects.postgresql import insert

from src.app.domain.ai.chat_models import (
    ChatModel,
    ChatModelListing,
    ChatModelRepository,
    ModelRef,
)
from src.app.domain.ai.providers import ProviderKind, ProviderStatus
from src.app.domain.users.value_objects.user_id import UserId
from src.app.domain.workspaces.value_objects import WorkspaceId
from src.app.infrastructure.persistence.sqlalchemy.models.ai_model import (
    AiChatModelModel,
    AiModelCatalogModel,
    AiProviderModel,
)
from src.app.infrastructure.persistence.sqlalchemy.models.workspace_model import WorkspaceModel
from src.app.infrastructure.persistence.sqlalchemy.repositories.ai_catalog_repository import (
    listed_of,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.provider_scope import (
    resolved_by,
)

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.ext.asyncio import AsyncSession
    from sqlalchemy.sql.elements import ColumnElement

    from src.app.domain.ai.chat_models import ChatModelChange

UNUSABLE_STATUSES = frozenset({ProviderStatus.UNFUNDED, ProviderStatus.INVALID})


def chat_model_of(row: AiChatModelModel) -> ChatModel:
    return ChatModel(
        id=row.id,
        workspace_id=WorkspaceId(row.workspace_id),
        ref=ModelRef(row.provider_id, row.model),
        label=row.label,
        is_default=row.is_default,
        max_output_tokens=row.max_output_tokens,
        input_usd_per_mtok=row.input_usd_per_mtok,
        output_usd_per_mtok=row.output_usd_per_mtok,
        tool_calling_confirmed=row.tool_calling_confirmed,
        effort_confirmed=row.effort_confirmed,
        context_window=row.context_window,
        verified_at=row.verified_at,
        created_by=None if row.created_by is None else UserId(row.created_by),
        created_at=row.created_at,
    )


def ref_matches(ref: ModelRef | None) -> ColumnElement[bool]:
    if ref is None:
        return AiChatModelModel.is_default.is_(True)
    if ref.provider_id is None:
        return AiChatModelModel.provider_id.is_(None)
    return and_(
        AiChatModelModel.provider_id == ref.provider_id, AiChatModelModel.model == ref.model
    )


def provider_usable(entry: AiChatModelModel, provider: AiProviderModel | None) -> bool:
    if provider is None:
        return entry.provider_id is None
    return provider.disabled_at is None and ProviderStatus(provider.status) not in (
        UNUSABLE_STATUSES
    )


def listing_of(
    entry: AiChatModelModel,
    provider: AiProviderModel | None,
    listed: AiModelCatalogModel | None,
) -> ChatModelListing:
    return ChatModelListing(
        entry=chat_model_of(entry),
        provider_name=None if provider is None else provider.name,
        provider_kind=None if provider is None else ProviderKind(provider.kind),
        provider_usable=provider_usable(entry, provider),
        catalog=None if listed is None else listed_of(listed),
        missing_since=None if listed is None else listed.missing_since,
        catalog_complete=provider is not None and provider.catalog_complete,
    )


class SqlAlchemyChatModelRepository(ChatModelRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def listing(self, workspace_id: WorkspaceId) -> list[ChatModelListing]:
        rows = await self._session.execute(
            select(AiChatModelModel, AiProviderModel, AiModelCatalogModel)
            .join(WorkspaceModel, WorkspaceModel.id == AiChatModelModel.workspace_id)
            .outerjoin(
                AiProviderModel,
                (AiProviderModel.id == AiChatModelModel.provider_id) & resolved_by(WorkspaceModel),
            )
            .outerjoin(
                AiModelCatalogModel,
                (AiModelCatalogModel.provider_id == AiChatModelModel.provider_id)
                & (AiModelCatalogModel.model == AiChatModelModel.model),
            )
            .where(AiChatModelModel.workspace_id == workspace_id.value)
            .order_by(AiChatModelModel.is_default.desc(), AiChatModelModel.created_at)
        )
        return [listing_of(entry, provider, listed) for entry, provider, listed in rows.tuples()]

    async def find(self, workspace_id: WorkspaceId, ref: ModelRef | None) -> ChatModel | None:
        row = await self._session.scalar(
            select(AiChatModelModel).where(
                AiChatModelModel.workspace_id == workspace_id.value, ref_matches(ref)
            )
        )
        return None if row is None else chat_model_of(row)

    async def get(self, workspace_id: WorkspaceId, entry_id: uuid.UUID) -> ChatModel | None:
        row = await self._session.scalar(
            select(AiChatModelModel).where(
                AiChatModelModel.workspace_id == workspace_id.value,
                AiChatModelModel.id == entry_id,
            )
        )
        return None if row is None else chat_model_of(row)

    async def count(self, workspace_id: WorkspaceId) -> int:
        found = await self._session.scalar(
            select(func.count())
            .select_from(AiChatModelModel)
            .where(AiChatModelModel.workspace_id == workspace_id.value)
        )
        return int(found or 0)

    async def add(self, entry: ChatModel) -> bool:
        inserted = await self._session.scalar(
            insert(AiChatModelModel)
            .values(
                id=entry.id,
                workspace_id=entry.workspace_id.value,
                provider_id=entry.ref.provider_id,
                model=entry.ref.model,
                label=entry.label,
                is_default=entry.is_default,
                max_output_tokens=entry.max_output_tokens,
                input_usd_per_mtok=entry.input_usd_per_mtok,
                output_usd_per_mtok=entry.output_usd_per_mtok,
                tool_calling_confirmed=entry.tool_calling_confirmed,
                effort_confirmed=entry.effort_confirmed,
                context_window=entry.context_window,
                verified_at=entry.verified_at,
                created_by=None if entry.created_by is None else entry.created_by.value,
                created_at=entry.created_at,
            )
            .on_conflict_do_nothing()
            .returning(AiChatModelModel.id)
        )
        return inserted is not None

    async def change(
        self, workspace_id: WorkspaceId, entry_id: uuid.UUID, change: ChatModelChange
    ) -> ChatModel | None:
        values: dict[str, Any] = {}
        if change.clear_label or change.label is not None:
            values["label"] = None if change.clear_label else change.label
        if change.clear_context_window or change.context_window is not None:
            values["context_window"] = (
                None if change.clear_context_window else change.context_window
            )
        if change.clear_prices:
            values.update(input_usd_per_mtok=None, output_usd_per_mtok=None)
        elif change.prices is not None:
            values.update(input_usd_per_mtok=change.prices[0], output_usd_per_mtok=change.prices[1])
        if not values:
            return await self.get(workspace_id, entry_id)
        row = await self._session.scalar(
            update(AiChatModelModel)
            .where(
                AiChatModelModel.workspace_id == workspace_id.value,
                AiChatModelModel.id == entry_id,
            )
            .values(**values)
            .returning(AiChatModelModel)
        )
        return None if row is None else chat_model_of(row)

    async def make_default(self, workspace_id: WorkspaceId, entry_id: uuid.UUID) -> bool:
        target = await self.get(workspace_id, entry_id)
        if target is None:
            return False
        await self._session.execute(
            update(AiChatModelModel)
            .where(
                AiChatModelModel.workspace_id == workspace_id.value,
                AiChatModelModel.is_default,
                AiChatModelModel.id != entry_id,
            )
            .values(is_default=False)
        )
        await self._session.execute(
            update(AiChatModelModel).where(AiChatModelModel.id == entry_id).values(is_default=True)
        )
        return True

    async def remove(self, workspace_id: WorkspaceId, entry_id: uuid.UUID) -> ChatModel | None:
        row = await self._session.scalar(
            delete(AiChatModelModel)
            .where(
                AiChatModelModel.workspace_id == workspace_id.value,
                AiChatModelModel.id == entry_id,
            )
            .returning(AiChatModelModel)
        )
        return None if row is None else chat_model_of(row)
