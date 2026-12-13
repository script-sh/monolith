from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import and_, delete, exists, func, or_, select, text
from sqlalchemy.dialects.postgresql import insert

from src.app.domain.ai.assignments import Purpose
from src.app.domain.ai.budget import (
    DEFAULT_PERSON_DAILY_USD,
    UNSETTLED,
    Budget,
    BudgetRepository,
    PersonUsage,
    Spend,
    UsageLine,
    UsageRepository,
)
from src.app.domain.ai.providers import ProviderKind
from src.app.domain.users.value_objects.user_id import UserId
from src.app.domain.workspaces.value_objects import WorkspaceId
from src.app.infrastructure.persistence.sqlalchemy.models.ai_model import (
    AiAssignmentModel,
    AiBudgetModel,
    AiChatModelModel,
    AiModelCatalogModel,
    AiProviderModel,
    AiUsageModel,
)
from src.app.infrastructure.persistence.sqlalchemy.models.policy_model import (
    WorkspacePolicyModel,
)
from src.app.infrastructure.persistence.sqlalchemy.models.user_model import UserModel
from src.app.infrastructure.persistence.sqlalchemy.models.workspace_model import WorkspaceModel
from src.app.infrastructure.persistence.sqlalchemy.repositories.ai_spend import spend_of
from src.app.infrastructure.persistence.sqlalchemy.repositories.provider_scope import (
    resolved_by,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession


CONVERT_EXPIRED = text(
    """
    WITH expired AS (
        DELETE FROM ai_reservations WHERE expires_at < now()
        RETURNING workspace_id, purpose, provider_id, provider_kind, model, user_id, operator_id,
                  amount_usd
    )
    INSERT INTO ai_usage (id, at, workspace_id, purpose, source, provider_id, provider_kind,
                          model, user_id, operator_id, cost_usd, cost_estimated, outcome)
    SELECT gen_random_uuid(), now(), workspace_id, purpose, 'workspace', provider_id,
           provider_kind, model, user_id, operator_id, amount_usd, true, :outcome
    FROM expired
    RETURNING id
    """
)


class SqlAlchemyBudgetRepository(BudgetRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, workspace_id: WorkspaceId) -> Budget | None:
        model = await self._session.get(AiBudgetModel, workspace_id.value)
        if model is None:
            return None
        return Budget(
            workspace_id=WorkspaceId(model.workspace_id),
            monthly_usd=model.monthly_usd,
            daily_usd=model.daily_usd,
            updated_by=None if model.updated_by is None else UserId(model.updated_by),
            updated_at=model.updated_at,
        )

    async def upsert(self, budget: Budget) -> None:
        values = {
            "workspace_id": budget.workspace_id.value,
            "monthly_usd": budget.monthly_usd,
            "daily_usd": budget.daily_usd,
            "updated_by": None if budget.updated_by is None else budget.updated_by.value,
            "updated_at": budget.updated_at,
        }
        await self._session.execute(
            insert(AiBudgetModel)
            .values(**values)
            .on_conflict_do_update(
                index_elements=["workspace_id"],
                set_={key: value for key, value in values.items() if key != "workspace_id"},
            )
        )

    async def remove(self, workspace_id: WorkspaceId) -> None:
        await self._session.execute(
            delete(AiBudgetModel).where(AiBudgetModel.workspace_id == workspace_id.value)
        )

    async def spend(self, workspace_id: WorkspaceId) -> Spend:
        return await spend_of(self._session, workspace_id)

    async def assignment_without_cost_source(self, workspace_id: WorkspaceId) -> bool:
        found = await self._session.scalar(
            select(
                exists().where(
                    AiAssignmentModel.workspace_id == workspace_id.value,
                    or_(
                        and_(
                            AiAssignmentModel.purpose == Purpose.TRANSCRIBE.value,
                            AiAssignmentModel.usd_per_minute.is_(None),
                        ),
                        and_(
                            AiAssignmentModel.purpose.not_in(
                                (Purpose.TRANSCRIBE.value, Purpose.AGENT.value)
                            ),
                            AiAssignmentModel.input_usd_per_mtok.is_(None),
                            AiAssignmentModel.provider_id.in_(
                                select(AiProviderModel.id)
                                .join(WorkspaceModel, resolved_by(WorkspaceModel))
                                .where(
                                    WorkspaceModel.id == workspace_id.value,
                                    AiProviderModel.kind != "openrouter",
                                )
                            ),
                        ),
                    ),
                )
            )
        )
        return bool(found) or bool(await self._chat_model_without_cost_source(workspace_id))

    async def _chat_model_without_cost_source(self, workspace_id: WorkspaceId) -> bool | None:
        unpriced = (
            select(AiChatModelModel.id)
            .join(WorkspaceModel, WorkspaceModel.id == AiChatModelModel.workspace_id)
            .join(
                AiProviderModel,
                (AiProviderModel.id == AiChatModelModel.provider_id) & resolved_by(WorkspaceModel),
            )
            .where(
                AiChatModelModel.workspace_id == workspace_id.value,
                AiChatModelModel.input_usd_per_mtok.is_(None),
                AiProviderModel.kind != ProviderKind.OPENROUTER.value,
                ~exists().where(
                    AiModelCatalogModel.provider_id == AiChatModelModel.provider_id,
                    AiModelCatalogModel.model == AiChatModelModel.model,
                    AiModelCatalogModel.input_usd_per_mtok.is_not(None),
                ),
            )
        )
        return await self._session.scalar(select(exists(unpriced)))

    async def person_limit(self, workspace_id: WorkspaceId) -> Decimal:
        found = await self._session.scalar(
            select(WorkspacePolicyModel.assistant_person_daily_usd).where(
                WorkspacePolicyModel.workspace_id == workspace_id.value
            )
        )
        return DEFAULT_PERSON_DAILY_USD if found is None else Decimal(found)

    async def set_person_limit(self, workspace_id: WorkspaceId, daily_usd: Decimal) -> None:
        await self._session.execute(
            insert(WorkspacePolicyModel)
            .values(
                workspace_id=workspace_id.value,
                analysis_gate="off",
                assistant_person_daily_usd=daily_usd,
            )
            .on_conflict_do_update(
                index_elements=[WorkspacePolicyModel.workspace_id],
                set_={"assistant_person_daily_usd": daily_usd},
            )
        )


class SqlAlchemyUsageRepository(UsageRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def report(self, workspace_id: WorkspaceId, days: int) -> list[UsageLine]:
        rows = await self._session.execute(
            select(
                AiUsageModel.purpose,
                AiUsageModel.source,
                AiUsageModel.provider_id,
                AiUsageModel.provider_kind,
                AiUsageModel.model,
                func.count(),
                func.coalesce(func.sum(AiUsageModel.input_tokens), 0),
                func.coalesce(func.sum(AiUsageModel.output_tokens), 0),
                func.coalesce(func.sum(AiUsageModel.cost_usd), 0),
                func.count().filter(AiUsageModel.cost_usd.is_(None)),
                func.coalesce(func.sum(AiUsageModel.audio_ms), 0),
            )
            .where(
                AiUsageModel.workspace_id == workspace_id.value,
                AiUsageModel.at >= func.now() - func.make_interval(0, 0, 0, days),
            )
            .group_by(
                AiUsageModel.purpose,
                AiUsageModel.source,
                AiUsageModel.provider_id,
                AiUsageModel.provider_kind,
                AiUsageModel.model,
            )
            .order_by(AiUsageModel.purpose, AiUsageModel.source, AiUsageModel.model)
        )
        return [
            UsageLine(
                purpose=purpose,
                source=source,
                provider_id=None if provider_id is None else str(provider_id),
                provider_kind=provider_kind,
                model=model,
                calls=int(calls),
                input_tokens=int(input_tokens or 0),
                output_tokens=int(output_tokens or 0),
                cost_usd=Decimal(cost or 0),
                unknown_cost_calls=int(unknown),
                audio_ms=int(audio_ms or 0),
            )
            for (
                purpose,
                source,
                provider_id,
                provider_kind,
                model,
                calls,
                input_tokens,
                output_tokens,
                cost,
                unknown,
                audio_ms,
            ) in rows.tuples()
        ]

    async def people(self, workspace_id: WorkspaceId, days: int) -> list[PersonUsage]:
        cost = func.coalesce(func.sum(AiUsageModel.cost_usd), 0)
        rows = await self._session.execute(
            select(
                AiUsageModel.user_id,
                UserModel.username,
                func.count(),
                cost,
                func.count().filter(AiUsageModel.cost_usd.is_(None)),
            )
            .join(UserModel, UserModel.id == AiUsageModel.user_id, isouter=True)
            .where(
                AiUsageModel.workspace_id == workspace_id.value,
                AiUsageModel.source == "workspace",
                AiUsageModel.user_id.is_not(None),
                AiUsageModel.at >= func.now() - func.make_interval(0, 0, 0, days),
            )
            .group_by(AiUsageModel.user_id, UserModel.username)
            .order_by(cost.desc(), AiUsageModel.user_id)
        )
        return [
            PersonUsage(
                user_id=int(user_id),
                username=username,
                calls=int(calls),
                cost_usd=Decimal(spent or 0),
                unknown_cost_calls=int(unknown),
            )
            for user_id, username, calls, spent, unknown in rows.tuples()
            if user_id is not None
        ]

    async def convert_expired(self) -> int:
        converted = await self._session.execute(CONVERT_EXPIRED, {"outcome": UNSETTLED})
        return len(converted.all())

    async def maintain(self) -> None:
        await self._session.execute(text("SELECT ai_usage_maintain()"))
        await self._session.execute(text("SELECT assistant.messages_maintain()"))
