from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import case, func, select

from src.app.domain.ai.budget import Spend
from src.app.infrastructure.persistence.sqlalchemy.models.ai_model import (
    AiReservationModel,
    AiUsageModel,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from src.app.domain.workspaces.value_objects import WorkspaceId

UTC_NOW = func.timezone("UTC", func.now())
MONTH_START = func.timezone("UTC", func.date_trunc("month", UTC_NOW))
DAY_START = func.timezone("UTC", func.date_trunc("day", UTC_NOW))


async def spend_of(session: AsyncSession, workspace_id: WorkspaceId) -> Spend:
    spent = (
        await session.execute(
            select(
                func.coalesce(func.sum(AiUsageModel.cost_usd), 0),
                func.coalesce(
                    func.sum(case((AiUsageModel.at >= DAY_START, AiUsageModel.cost_usd), else_=0)),
                    0,
                ),
            ).where(
                AiUsageModel.workspace_id == workspace_id.value,
                AiUsageModel.source == "workspace",
                AiUsageModel.at >= MONTH_START,
            )
        )
    ).one()
    held = await session.scalar(
        select(func.coalesce(func.sum(AiReservationModel.amount_usd), 0)).where(
            AiReservationModel.workspace_id == workspace_id.value
        )
    )
    return Spend(Decimal(spent[0]), Decimal(spent[1]), Decimal(held or 0))
