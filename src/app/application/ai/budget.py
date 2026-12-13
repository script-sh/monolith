from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_UP, Decimal
from typing import TYPE_CHECKING, Final

from src.app.application.common.policies.access_policy import Permission, assert_can
from src.app.application.common.ports.ai_ledger import UsageEntry
from src.app.core.errors.base import PaymentRequiredError, ValidationError
from src.app.domain.ai.budget import (
    DEFAULT_USAGE_DAYS,
    MAX_BUDGET,
    MAX_PERSON_DAILY_USD,
    MAX_USAGE_DAYS,
    MIN_BUDGET,
    MIN_USAGE_DAYS,
    TEST_PURPOSE,
    Budget,
)
from src.app.domain.workspaces.activity import Action

if TYPE_CHECKING:
    from src.app.application.common.policies.access_policy import Principal
    from src.app.application.common.ports.ai_ledger import AiLedger
    from src.app.application.common.ports.ai_models import ProbeResult
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.domain.ai.budget import (
        BudgetRepository,
        PersonUsage,
        Spend,
        UsageLine,
        UsageRepository,
    )
    from src.app.domain.ai.providers import Provider, ProviderScope
    from src.app.domain.workspaces.activity import ActivityLog
    from src.app.domain.workspaces.repositories import WorkspaceRepository
    from src.app.domain.workspaces.value_objects import WorkspaceId

logger = logging.getLogger(__name__)

CHARS_PER_TOKEN: Final = 3
PER_MILLION: Final = Decimal(1_000_000)
SECONDS_PER_MINUTE: Final = Decimal(60)
MONEY_STEP: Final = Decimal("0.000001")
CENTS_EXPONENT: Final = -2
_RANGE_MESSAGE: Final = f"A budget is {MIN_BUDGET} to {MAX_BUDGET} in whole cents."


class BudgetExceededError(PaymentRequiredError):
    code = "ai_budget_exceeded"

    def __init__(self) -> None:
        super().__init__("This workspace's AI budget has no room left for this call.")


class CostUnknownError(PaymentRequiredError):
    code = "ai_cost_unknown"

    def __init__(self) -> None:
        super().__init__(
            "This workspace has an AI budget, but this model has no cost source: use OpenRouter "
            "or enter the model's prices on its assignment."
        )


class BudgetNeedsCostError(ValidationError):
    code = "ai_budget_needs_cost"

    def __init__(self) -> None:
        super().__init__(
            "A budget needs every assigned model to have a cost source: OpenRouter, or prices "
            "entered on the assignment."
        )


class InvalidMonthlyBudgetError(ValidationError):
    field = "monthly_usd"


class InvalidDailyBudgetError(ValidationError):
    field = "daily_usd"


class InvalidPersonLimitError(ValidationError):
    field = "daily_usd"


class InvalidUsageWindowError(ValidationError):
    field = "days"


def money(value: Decimal) -> Decimal:
    return value.quantize(MONEY_STEP, rounding=ROUND_UP)


def priced_estimate(
    prompt_chars: int,
    max_output_tokens: int,
    input_usd_per_mtok: Decimal,
    output_usd_per_mtok: Decimal,
) -> Decimal:
    input_tokens = -(-prompt_chars // CHARS_PER_TOKEN)
    return money(
        (input_tokens * input_usd_per_mtok + max_output_tokens * output_usd_per_mtok) / PER_MILLION
    )


def cost_of_tokens(
    input_tokens: int | None,
    output_tokens: int | None,
    input_usd_per_mtok: Decimal | None,
    output_usd_per_mtok: Decimal | None,
) -> Decimal | None:
    if (
        input_tokens is None
        or output_tokens is None
        or input_usd_per_mtok is None
        or output_usd_per_mtok is None
    ):
        return None
    return money(
        (input_tokens * input_usd_per_mtok + output_tokens * output_usd_per_mtok) / PER_MILLION
    )


def cost_of_audio(billed_ms: int, usd_per_minute: Decimal | None) -> Decimal | None:
    if usd_per_minute is None:
        return None
    return money(Decimal(-(-billed_ms // 1000)) * usd_per_minute / SECONDS_PER_MINUTE)


def unpriced_estimate(minimum: Decimal, recent_highest: Decimal | None) -> Decimal:
    return money(max(minimum, recent_highest or Decimal(0)))


def assert_room(budget: Budget, spend: Spend, estimate: Decimal) -> None:
    committed = spend.held_usd + estimate
    if budget.monthly_usd is not None and spend.month_usd + committed > budget.monthly_usd:
        raise BudgetExceededError
    if budget.daily_usd is not None and spend.today_usd + committed > budget.daily_usd:
        raise BudgetExceededError


@dataclass(frozen=True, slots=True)
class BudgetDTO:
    monthly_usd: Decimal | None
    daily_usd: Decimal | None
    spent_month_usd: Decimal
    spent_today_usd: Decimal
    held_usd: Decimal


@dataclass(frozen=True, slots=True)
class UsageDTO:
    items: list[UsageLine]
    total_cost_usd: Decimal
    people: list[PersonUsage]


@dataclass(frozen=True, slots=True)
class PersonLimitDTO:
    daily_usd: Decimal


def _dto(budget: Budget | None, spend: Spend) -> BudgetDTO:
    return BudgetDTO(
        monthly_usd=None if budget is None else budget.monthly_usd,
        daily_usd=None if budget is None else budget.daily_usd,
        spent_month_usd=spend.month_usd,
        spent_today_usd=spend.today_usd,
        held_usd=spend.held_usd,
    )


class GetBudget:
    def __init__(self, budgets: BudgetRepository) -> None:
        self._budgets = budgets

    async def execute(self, actor: Principal, workspace_id: WorkspaceId) -> BudgetDTO:
        assert_can(actor, workspace_id, Permission.MANAGE)
        return _dto(await self._budgets.get(workspace_id), await self._budgets.spend(workspace_id))


class SetBudget:
    def __init__(
        self,
        budgets: BudgetRepository,
        workspaces: WorkspaceRepository,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
    ) -> None:
        self._budgets = budgets
        self._workspaces = workspaces
        self._unit_of_work = unit_of_work
        self._activity = activity

    async def execute(
        self,
        actor: Principal,
        workspace_id: WorkspaceId,
        *,
        monthly_usd: Decimal | None,
        daily_usd: Decimal | None,
    ) -> BudgetDTO:
        assert_can(actor, workspace_id, Permission.MANAGE)
        if not _in_range(monthly_usd):
            raise InvalidMonthlyBudgetError(_RANGE_MESSAGE)
        if not _in_range(daily_usd):
            raise InvalidDailyBudgetError(_RANGE_MESSAGE)
        await self._workspaces.lock(workspace_id)
        now = datetime.now(UTC)
        stored: Budget | None = None
        if monthly_usd is None and daily_usd is None:
            await self._budgets.remove(workspace_id)
        else:
            if await self._budgets.assignment_without_cost_source(workspace_id):
                raise BudgetNeedsCostError
            stored = Budget(workspace_id, monthly_usd, daily_usd, actor.user_id, now)
            await self._budgets.upsert(stored)
        await self._activity.record(
            workspace_id,
            actor.user_id,
            Action.AI_BUDGET_SET,
            {
                "monthly_usd": None if monthly_usd is None else str(monthly_usd),
                "daily_usd": None if daily_usd is None else str(daily_usd),
            },
            now,
        )
        spend = await self._budgets.spend(workspace_id)
        await self._unit_of_work.commit()
        return _dto(stored, spend)


def _in_range(value: Decimal | None) -> bool:
    if value is None:
        return True
    exponent = value.as_tuple().exponent
    return (
        value.is_finite()
        and MIN_BUDGET <= value <= MAX_BUDGET
        and isinstance(exponent, int)
        and exponent >= CENTS_EXPONENT
    )


class GetUsage:
    def __init__(self, usage: UsageRepository) -> None:
        self._usage = usage

    async def execute(
        self, actor: Principal, workspace_id: WorkspaceId, days: int = DEFAULT_USAGE_DAYS
    ) -> UsageDTO:
        assert_can(actor, workspace_id, Permission.MANAGE)
        if not MIN_USAGE_DAYS <= days <= MAX_USAGE_DAYS:
            raise InvalidUsageWindowError(f"days is {MIN_USAGE_DAYS} to {MAX_USAGE_DAYS}.")
        lines = await self._usage.report(workspace_id, days)
        return UsageDTO(
            lines,
            sum((line.cost_usd for line in lines), Decimal(0)),
            await self._usage.people(workspace_id, days),
        )


class PersonLimit:
    """Each person's daily cap on the workspace's own models for the assistant and dictation
    (B5 F4); 0 turns it off."""

    def __init__(
        self,
        budgets: BudgetRepository,
        workspaces: WorkspaceRepository,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
    ) -> None:
        self._budgets = budgets
        self._workspaces = workspaces
        self._unit_of_work = unit_of_work
        self._activity = activity

    async def get(self, actor: Principal, workspace_id: WorkspaceId) -> PersonLimitDTO:
        assert_can(actor, workspace_id, Permission.MANAGE)
        return PersonLimitDTO(await self._budgets.person_limit(workspace_id))

    async def set(
        self, actor: Principal, workspace_id: WorkspaceId, daily_usd: Decimal
    ) -> PersonLimitDTO:
        assert_can(actor, workspace_id, Permission.MANAGE)
        if daily_usd != 0 and not _in_range(daily_usd):
            raise InvalidPersonLimitError(
                f"A person's daily cap is 0 (off) or {MIN_BUDGET} to {MAX_PERSON_DAILY_USD} "
                "in whole cents."
            )
        await self._workspaces.lock(workspace_id)
        await self._budgets.set_person_limit(workspace_id, daily_usd)
        await self._activity.record(
            workspace_id,
            actor.user_id,
            Action.AI_PERSON_LIMIT_SET,
            {"daily_usd": str(daily_usd)},
            datetime.now(UTC),
        )
        await self._unit_of_work.commit()
        return PersonLimitDTO(daily_usd)


class MaintainAiUsage:
    def __init__(self, usage: UsageRepository, unit_of_work: UnitOfWork) -> None:
        self._usage = usage
        self._unit_of_work = unit_of_work

    async def execute(self) -> int:
        converted = await self._usage.convert_expired()
        await self._usage.maintain()
        await self._unit_of_work.commit()
        return converted


async def record_test_usage(
    ledger: AiLedger,
    owner: ProviderScope,
    provider: Provider,
    model: str,
    result: ProbeResult,
    user_id: int,
    prices: tuple[Decimal | None, Decimal | None] = (None, None),
) -> None:
    cost = result.cost_usd
    if cost is None:
        cost = cost_of_tokens(result.input_tokens, result.output_tokens, *prices)
    entry = UsageEntry(
        workspace_id=owner.workspace_id,
        organization_id=owner.organization_id,
        purpose=TEST_PURPOSE,
        source="workspace",
        provider_id=provider.id,
        provider_kind=provider.kind.value,
        model=model,
        user_id=user_id,
        operator_id=None,
        input_tokens=result.input_tokens,
        output_tokens=result.output_tokens,
        audio_ms=result.audio_ms,
        cost_usd=cost,
        cost_estimated=False,
        outcome=result.outcome.value,
    )
    try:
        await ledger.settle(entry, None)
    except Exception as failure:
        logger.warning("ai_test_usage_not_recorded", extra={"reason": type(failure).__name__})
