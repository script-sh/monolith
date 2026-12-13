from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import delete, exists, select
from sqlalchemy.dialects.postgresql import insert

from src.app.application.common.ports.ai_models import (
    AiRouting,
    AssignedChatModel,
    AssignedModel,
    UnreachableAssignment,
)
from src.app.domain.ai.assignments import (
    Assignment,
    AssignmentListing,
    AssignmentRepository,
    Purpose,
)
from src.app.domain.ai.budget import DEFAULT_PERSON_DAILY_USD
from src.app.domain.ai.providers import ProviderKind, ProviderStatus
from src.app.domain.users.value_objects.user_id import UserId
from src.app.domain.workspaces.value_objects import WorkspaceId
from src.app.infrastructure.persistence.sqlalchemy.models.ai_model import (
    AiAssignmentModel,
    AiBudgetModel,
    AiChatModelModel,
    AiModelCatalogModel,
    AiProviderModel,
)
from src.app.infrastructure.persistence.sqlalchemy.models.policy_model import (
    WorkspacePolicyModel,
)
from src.app.infrastructure.persistence.sqlalchemy.models.workspace_model import WorkspaceModel
from src.app.infrastructure.persistence.sqlalchemy.repositories.ai_chat_model_repository import (
    listing_of,
    ref_matches,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.provider_scope import (
    resolved_by,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from src.app.domain.ai.chat_models import ModelRef


def _assignment(model: AiAssignmentModel) -> Assignment:
    return Assignment(
        workspace_id=WorkspaceId(model.workspace_id),
        purpose=Purpose(model.purpose),
        provider_id=model.provider_id,
        model=model.model,
        max_output_tokens=model.max_output_tokens,
        updated_by=None if model.updated_by is None else UserId(model.updated_by),
        updated_at=model.updated_at,
        input_usd_per_mtok=model.input_usd_per_mtok,
        output_usd_per_mtok=model.output_usd_per_mtok,
        usd_per_minute=model.usd_per_minute,
    )


class SqlAlchemyAssignmentRepository(AssignmentRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def listing(self, workspace_id: WorkspaceId) -> list[AssignmentListing]:
        rows = await self._session.execute(
            select(AiAssignmentModel, AiProviderModel.name, AiProviderModel.kind)
            .join(WorkspaceModel, WorkspaceModel.id == AiAssignmentModel.workspace_id)
            .join(
                AiProviderModel,
                (AiProviderModel.id == AiAssignmentModel.provider_id) & resolved_by(WorkspaceModel),
            )
            .where(AiAssignmentModel.workspace_id == workspace_id.value)
            .order_by(AiAssignmentModel.purpose)
        )
        return [
            AssignmentListing(_assignment(model), name, ProviderKind(kind))
            for model, name, kind in rows.tuples()
        ]

    async def upsert(self, assignment: Assignment) -> None:
        values = {
            "workspace_id": assignment.workspace_id.value,
            "purpose": assignment.purpose.value,
            "provider_id": assignment.provider_id,
            "model": assignment.model,
            "max_output_tokens": assignment.max_output_tokens,
            "input_usd_per_mtok": assignment.input_usd_per_mtok,
            "output_usd_per_mtok": assignment.output_usd_per_mtok,
            "usd_per_minute": assignment.usd_per_minute,
            "updated_by": None if assignment.updated_by is None else assignment.updated_by.value,
            "updated_at": assignment.updated_at,
        }
        statement = insert(AiAssignmentModel).values(**values)
        await self._session.execute(
            statement.on_conflict_do_update(
                index_elements=["workspace_id", "purpose"],
                set_={
                    key: value
                    for key, value in values.items()
                    if key not in {"workspace_id", "purpose"}
                },
            )
        )

    async def remove(self, workspace_id: WorkspaceId, purpose: Purpose) -> bool:
        removed = await self._session.scalar(
            delete(AiAssignmentModel)
            .where(
                AiAssignmentModel.workspace_id == workspace_id.value,
                AiAssignmentModel.purpose == purpose.value,
            )
            .returning(AiAssignmentModel.purpose)
        )
        return removed is not None


class SqlAlchemyAiRouting(AiRouting):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def assignment(
        self, workspace_id: WorkspaceId, purpose: Purpose
    ) -> AssignedModel | UnreachableAssignment | None:
        row = (
            await self._session.execute(
                select(
                    AiAssignmentModel,
                    AiProviderModel,
                    WorkspacePolicyModel.assistant_person_daily_usd,
                    AiModelCatalogModel.forced_tools,
                )
                .join(WorkspaceModel, WorkspaceModel.id == AiAssignmentModel.workspace_id)
                .outerjoin(
                    AiProviderModel,
                    (AiProviderModel.id == AiAssignmentModel.provider_id)
                    & resolved_by(WorkspaceModel),
                )
                .outerjoin(
                    WorkspacePolicyModel,
                    WorkspacePolicyModel.workspace_id == AiAssignmentModel.workspace_id,
                )
                .outerjoin(
                    AiModelCatalogModel,
                    (AiModelCatalogModel.provider_id == AiAssignmentModel.provider_id)
                    & (AiModelCatalogModel.model == AiAssignmentModel.model),
                )
                .where(
                    AiAssignmentModel.workspace_id == workspace_id.value,
                    AiAssignmentModel.purpose == purpose.value,
                )
            )
        ).one_or_none()
        if row is None:
            return None
        assigned, provider, person_daily_usd, forced_tools = row
        if provider is None:
            return UnreachableAssignment(assigned.provider_id, assigned.model)
        return AssignedModel(
            provider_id=provider.id,
            provider_name=provider.name,
            kind=ProviderKind(provider.kind),
            status=ProviderStatus(provider.status),
            disabled=provider.disabled_at is not None,
            model=assigned.model,
            max_output_tokens=assigned.max_output_tokens,
            input_usd_per_mtok=assigned.input_usd_per_mtok,
            output_usd_per_mtok=assigned.output_usd_per_mtok,
            usd_per_minute=assigned.usd_per_minute,
            person_daily_usd=DEFAULT_PERSON_DAILY_USD
            if person_daily_usd is None
            else Decimal(person_daily_usd),
            forced_tools=forced_tools is not False,
        )

    async def chat_model(
        self, workspace_id: WorkspaceId, ref: ModelRef | None
    ) -> AssignedChatModel | None:
        row = (
            await self._session.execute(
                select(
                    AiChatModelModel,
                    AiProviderModel,
                    AiModelCatalogModel,
                    WorkspacePolicyModel.assistant_person_daily_usd,
                    exists().where(AiBudgetModel.workspace_id == workspace_id.value),
                )
                .join(WorkspaceModel, WorkspaceModel.id == AiChatModelModel.workspace_id)
                .outerjoin(
                    AiProviderModel,
                    (AiProviderModel.id == AiChatModelModel.provider_id)
                    & resolved_by(WorkspaceModel),
                )
                .outerjoin(
                    AiModelCatalogModel,
                    (AiModelCatalogModel.provider_id == AiChatModelModel.provider_id)
                    & (AiModelCatalogModel.model == AiChatModelModel.model),
                )
                .outerjoin(
                    WorkspacePolicyModel,
                    WorkspacePolicyModel.workspace_id == AiChatModelModel.workspace_id,
                )
                .where(AiChatModelModel.workspace_id == workspace_id.value, ref_matches(ref))
            )
        ).one_or_none()
        if row is None:
            return None
        entry, provider, listed, person_daily_usd, has_budget = row
        found = listing_of(entry, provider, listed)
        assigned = None
        if provider is not None:
            prices = found.effective().prices
            assigned = AssignedModel(
                provider_id=provider.id,
                provider_name=provider.name,
                kind=ProviderKind(provider.kind),
                status=ProviderStatus(provider.status),
                disabled=provider.disabled_at is not None,
                model=entry.model,
                max_output_tokens=entry.max_output_tokens,
                input_usd_per_mtok=None if prices is None else prices[0],
                output_usd_per_mtok=None if prices is None else prices[1],
                person_daily_usd=DEFAULT_PERSON_DAILY_USD
                if person_daily_usd is None
                else Decimal(person_daily_usd),
            )
        return AssignedChatModel(found, assigned, bool(has_budget))
