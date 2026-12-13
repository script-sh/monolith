from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

from sqlalchemy import delete, func, select, text

from src.app.application.ai.budget import (
    CostUnknownError,
    assert_room,
    priced_estimate,
    unpriced_estimate,
)
from src.app.application.common.ports.ai_ledger import AiLedger, Reservation, UsageEntry
from src.app.domain.ai.budget import Budget, has_cost_source
from src.app.infrastructure.persistence.sqlalchemy.models.ai_model import (
    AiBudgetModel,
    AiReservationModel,
    AiUsageModel,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.ai_provider_repository import (
    SqlAlchemyProviderRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.ai_spend import spend_of

if TYPE_CHECKING:
    from decimal import Decimal

    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from src.app.application.common.ports.ai_models import Caller, Route
    from src.app.domain.ai.providers import ProviderFailure

logger = logging.getLogger(__name__)

RECENT_CALLS: Final = 20
RECENT_DAYS: Final = 30
EXPIRY_MARGIN_SECONDS: Final = 60
TIMEOUTS_HELD: Final = 3
_SPEND: Final = text(
    "UPDATE assistant.sessions SET spent_input_tokens = spent_input_tokens + :input, "
    "spent_output_tokens = spent_output_tokens + :output, spent_usd = spent_usd + :cost "
    "WHERE id = :session"
)


class SqlAlchemyAiLedger(AiLedger):
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        timeout_seconds: float,
        min_reserve_usd: Decimal,
    ) -> None:
        self._sessions = session_factory
        self._hold_seconds = TIMEOUTS_HELD * timeout_seconds + EXPIRY_MARGIN_SECONDS
        self._min_reserve = min_reserve_usd

    async def reserve(self, route: Route, caller: Caller, prompt_chars: int) -> Reservation | None:
        return await self._reserve(route, caller, None, prompt_chars)

    async def reserve_amount(
        self, route: Route, caller: Caller, amount_usd: Decimal | None
    ) -> Reservation | None:
        return await self._reserve(route, caller, amount_usd, None)

    async def _reserve(
        self, route: Route, caller: Caller, amount_usd: Decimal | None, prompt_chars: int | None
    ) -> Reservation | None:
        assert route.kind is not None
        async with self._sessions() as session, session.begin():
            row = await session.scalar(
                select(AiBudgetModel)
                .where(AiBudgetModel.workspace_id == route.workspace_id.value)
                .with_for_update()
            )
            if row is None:
                return None
            if not has_cost_source(
                route.kind, route.input_usd_per_mtok, route.purpose, route.usd_per_minute
            ):
                raise CostUnknownError
            budget = Budget(
                route.workspace_id, row.monthly_usd, row.daily_usd, None, row.updated_at
            )
            if prompt_chars is None:
                if amount_usd is None:
                    raise CostUnknownError
                estimate = amount_usd
            else:
                estimate = await self._estimate(session, route, prompt_chars)
            assert_room(budget, await spend_of(session, route.workspace_id), estimate)
            reservation = Reservation(uuid.uuid7(), estimate)
            session.add(
                AiReservationModel(
                    id=reservation.id,
                    workspace_id=route.workspace_id.value,
                    amount_usd=estimate,
                    expires_at=func.now()
                    + func.make_interval(0, 0, 0, 0, 0, 0, self._hold_seconds),
                    purpose=route.purpose.value,
                    provider_id=route.provider_id,
                    provider_kind=route.kind.value,
                    model=route.model,
                    user_id=caller.user_id,
                    operator_id=caller.operator_id,
                )
            )
            return reservation

    async def _estimate(self, session: AsyncSession, route: Route, prompt_chars: int) -> Decimal:
        if route.input_usd_per_mtok is not None and route.output_usd_per_mtok is not None:
            return priced_estimate(
                prompt_chars,
                route.max_output_tokens,
                route.input_usd_per_mtok,
                route.output_usd_per_mtok,
            )
        recent = (
            select(AiUsageModel.cost_usd)
            .where(
                AiUsageModel.workspace_id == route.workspace_id.value,
                AiUsageModel.provider_id == route.provider_id,
                AiUsageModel.model == route.model,
                AiUsageModel.cost_usd.is_not(None),
                AiUsageModel.at > func.now() - func.make_interval(0, 0, 0, RECENT_DAYS),
            )
            .order_by(AiUsageModel.at.desc())
            .limit(RECENT_CALLS)
            .subquery()
        )
        highest = await session.scalar(select(func.max(recent.c.cost_usd)))
        return unpriced_estimate(self._min_reserve, highest)

    async def settle(self, entry: UsageEntry, reservation_id: uuid.UUID | None) -> bool:
        async with self._sessions() as session, session.begin():
            if reservation_id is not None:
                taken = await session.scalar(
                    delete(AiReservationModel)
                    .where(AiReservationModel.id == reservation_id)
                    .returning(AiReservationModel.id)
                )
                if taken is None:
                    logger.warning("ai_usage_already_converted")
                    return False
            session.add(
                AiUsageModel(
                    id=uuid.uuid7(),
                    at=datetime.now(UTC),
                    workspace_id=None if entry.workspace_id is None else entry.workspace_id.value,
                    organization_id=(
                        None if entry.organization_id is None else entry.organization_id.value
                    ),
                    purpose=entry.purpose,
                    source=entry.source,
                    provider_id=entry.provider_id,
                    provider_kind=entry.provider_kind,
                    model=entry.model,
                    user_id=entry.user_id,
                    operator_id=entry.operator_id,
                    session_id=entry.session_id,
                    agent=entry.agent,
                    input_tokens=entry.input_tokens,
                    output_tokens=entry.output_tokens,
                    audio_ms=entry.audio_ms,
                    input_usd_per_mtok=entry.input_usd_per_mtok,
                    output_usd_per_mtok=entry.output_usd_per_mtok,
                    cost_usd=entry.cost_usd,
                    cost_estimated=entry.cost_estimated,
                    outcome=entry.outcome,
                )
            )
            if entry.session_id is not None:
                await session.execute(
                    _SPEND,
                    {
                        "session": entry.session_id,
                        "input": entry.input_tokens or 0,
                        "output": entry.output_tokens or 0,
                        "cost": entry.cost_usd or 0,
                    },
                )
        return True

    async def provider_failed(self, provider_id: uuid.UUID, failure: ProviderFailure) -> None:
        async with self._sessions() as session, session.begin():
            await SqlAlchemyProviderRepository(session).record_failure(
                provider_id, failure, datetime.now(UTC)
            )

    async def provider_succeeded(self, provider_id: uuid.UUID) -> None:
        async with self._sessions() as session, session.begin():
            await SqlAlchemyProviderRepository(session).record_success(
                provider_id, datetime.now(UTC)
            )
