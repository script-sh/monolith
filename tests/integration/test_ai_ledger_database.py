from __future__ import annotations

import asyncio
import uuid
from decimal import Decimal
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import CursorResult, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.app.application.ai.budget import (
    BudgetExceededError,
    CostUnknownError,
    MaintainAiUsage,
)
from src.app.application.common.ports.ai_ledger import UsageEntry
from src.app.application.common.ports.ai_models import Caller, Route, RouteSource
from src.app.domain.ai.assignments import Purpose
from src.app.domain.ai.providers import ProviderFailure, ProviderKind
from src.app.infrastructure.persistence.sqlalchemy.repositories.ai_budget_repository import (
    SqlAlchemyBudgetRepository,
    SqlAlchemyUsageRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.ai_ledger import SqlAlchemyAiLedger
from src.app.infrastructure.persistence.sqlalchemy.unit_of_work import SqlAlchemyUnitOfWork
from tests._doubles import personal_workspace
from tests.integration._playbook_factory import insert_user

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from sqlalchemy.ext.asyncio import AsyncSession

    from src.app.domain.workspaces.value_objects import WorkspaceId

pytestmark = pytest.mark.integration

MINIMUM = Decimal("0.05")
CONTENDERS = 4
PROVIDER = uuid.UUID("aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")


@pytest.fixture
async def stage(session: AsyncSession, migrated_url: str) -> AsyncIterator[Stage]:
    user = await insert_user(session, "ledger@example.com", "ledger")
    await session.execute(text("DELETE FROM ai_usage"))
    await session.execute(text("DELETE FROM ai_reservations"))
    await session.commit()
    engine = create_async_engine(migrated_url)
    try:
        yield Stage(personal_workspace(user), async_sessionmaker(engine, expire_on_commit=False))
    finally:
        await engine.dispose()


class Stage:
    def __init__(self, workspace: WorkspaceId, factory: async_sessionmaker[AsyncSession]) -> None:
        self.workspace = workspace
        self.factory = factory
        self.ledger = SqlAlchemyAiLedger(factory, timeout_seconds=60, min_reserve_usd=MINIMUM)

    async def run(self, statement: str, **values: object) -> list[tuple[object, ...]]:
        async with self.factory() as opened, opened.begin():
            result = await opened.execute(text(statement), values)
            returned = isinstance(result, CursorResult) and result.returns_rows
            return [tuple(row) for row in result.all()] if returned else []

    async def budget(self, monthly: str | None, daily: str | None = None) -> None:
        await self.run(
            "INSERT INTO ai_budgets (workspace_id, monthly_usd, daily_usd, updated_at) "
            "VALUES (:w, :m, :d, now())",
            w=self.workspace.value,
            m=monthly,
            d=daily,
        )

    async def usage(
        self, cost: str | None, *, source: str = "workspace", purpose: str = "generate"
    ) -> None:
        await self.run(
            "INSERT INTO ai_usage (id, at, workspace_id, purpose, source, model, cost_usd, "
            "outcome) "
            "VALUES (:id, now(), :w, :p, :s, 'm', :c, 'ok')",
            id=uuid.uuid4(),
            w=self.workspace.value,
            p=purpose,
            s=source,
            c=cost,
        )

    def route(self, kind: ProviderKind = ProviderKind.OPENROUTER) -> Route:
        return Route(
            source=RouteSource.WORKSPACE,
            workspace_id=self.workspace,
            purpose=Purpose.GENERATE,
            kind=kind,
            model="m",
            max_output_tokens=512,
            identity="x",
            provider_id=PROVIDER,
        )

    def entry(self, cost: str | None = "0.04") -> UsageEntry:
        return UsageEntry(
            workspace_id=self.workspace,
            purpose="generate",
            source="workspace",
            provider_id=PROVIDER,
            provider_kind="openrouter",
            model="m",
            user_id=None,
            operator_id=None,
            input_tokens=None,
            output_tokens=None,
            cost_usd=None if cost is None else Decimal(cost),
            cost_estimated=False,
            outcome="ok",
        )

    async def spend(self) -> tuple[Decimal, Decimal, Decimal]:
        async with self.factory() as opened:
            found = await SqlAlchemyBudgetRepository(opened).spend(self.workspace)
        return found.month_usd, found.today_usd, found.held_usd


async def test_two_concurrent_calls_cannot_both_pass_the_last_dollar(stage: Stage) -> None:
    await stage.budget("0.06")
    await asyncio.gather(*(stage.run("SELECT pg_sleep(0.1)") for _ in range(CONTENDERS)))

    outcomes = await asyncio.gather(
        *(stage.ledger.reserve(stage.route(), Caller(user_id=1), 100) for _ in range(CONTENDERS)),
        return_exceptions=True,
    )

    granted = [item for item in outcomes if not isinstance(item, BaseException)]
    refused = [item for item in outcomes if isinstance(item, BudgetExceededError)]
    assert (len(granted), len(refused)) == (1, CONTENDERS - 1)
    assert (await stage.spend())[2] == MINIMUM


async def test_an_expired_reservation_still_counts_and_after_the_job_counts_once(
    stage: Stage,
) -> None:
    await stage.budget("0.06")
    await stage.run(
        "INSERT INTO ai_reservations (id, workspace_id, amount_usd, expires_at, purpose, model) "
        "VALUES (:id, :w, 0.05, now() - interval '1 hour', 'generate', 'm')",
        id=uuid.uuid4(),
        w=stage.workspace.value,
    )

    with pytest.raises(BudgetExceededError):
        await stage.ledger.reserve(stage.route(), Caller(), 100)
    before = await stage.spend()
    async with stage.factory() as opened:
        converted = await MaintainAiUsage(
            SqlAlchemyUsageRepository(opened), SqlAlchemyUnitOfWork(opened)
        ).execute()
    after = await stage.spend()
    rows = await stage.run("SELECT outcome, cost_estimated, cost_usd FROM ai_usage")

    assert (before, converted, after) == (
        (Decimal(0), Decimal(0), MINIMUM),
        1,
        (MINIMUM, MINIMUM, Decimal(0)),
    )
    assert rows == [("unsettled", True, MINIMUM)]


async def test_a_settle_that_arrives_after_the_job_converted_writes_no_second_row(
    stage: Stage,
) -> None:
    await stage.budget("10")
    held = await stage.ledger.reserve(stage.route(), Caller(), 100)
    assert held is not None
    await stage.run("UPDATE ai_reservations SET expires_at = now() - interval '1 second'")
    async with stage.factory() as opened:
        await MaintainAiUsage(
            SqlAlchemyUsageRepository(opened), SqlAlchemyUnitOfWork(opened)
        ).execute()

    written = await stage.ledger.settle(stage.entry(), held.id)

    assert written is False
    assert await stage.run("SELECT count(*) FROM ai_usage") == [(1,)]


async def test_a_settle_deletes_its_reservation_and_writes_one_row(stage: Stage) -> None:
    await stage.budget("10")
    held = await stage.ledger.reserve(stage.route(), Caller(user_id=7), 100)
    assert held is not None

    written = await stage.ledger.settle(stage.entry("0.02"), held.id)

    assert written is True
    assert await stage.run("SELECT count(*) FROM ai_reservations") == [(0,)]
    assert (await stage.spend())[0] == Decimal("0.02")


async def test_only_workspace_rows_count_against_a_budget_and_a_test_does(stage: Stage) -> None:
    await stage.budget("100")
    await stage.usage("5.000000", source="platform")
    await stage.usage("0.040000", purpose="test")
    await stage.usage(None)

    assert await stage.spend() == (Decimal("0.04"), Decimal("0.04"), Decimal(0))


async def test_a_day_cap_refuses_while_the_month_has_room(stage: Stage) -> None:
    await stage.budget("100", "0.06")
    await stage.usage("0.020000")

    with pytest.raises(BudgetExceededError):
        await stage.ledger.reserve(stage.route(), Caller(), 100)


async def test_a_budget_with_no_cost_source_refuses_and_without_a_budget_nothing_is_held(
    stage: Stage,
) -> None:
    unbudgeted = await stage.ledger.reserve(stage.route(ProviderKind.OPENAI), Caller(), 100)
    await stage.budget("10")

    with pytest.raises(CostUnknownError):
        await stage.ledger.reserve(stage.route(ProviderKind.OPENAI), Caller(), 100)
    assert unbudgeted is None
    assert await stage.run("SELECT count(*) FROM ai_reservations") == [(0,)]


async def test_the_first_insert_lands_and_the_job_makes_the_months_ahead(stage: Stage) -> None:
    await stage.ledger.settle(stage.entry(), None)
    children = (
        "SELECT count(*) FROM pg_inherits i JOIN pg_class p ON p.oid = i.inhparent "
        "WHERE p.relname = 'ai_usage'"
    )
    before = await stage.run(children)
    await stage.run(
        "DO $$ DECLARE c text; BEGIN FOR c IN SELECT relname FROM pg_class "
        "WHERE relname ~ '^ai_usage_[0-9]{4}_[0-9]{2}$' AND relname > "
        "'ai_usage_' || to_char(now() AT TIME ZONE 'UTC', 'YYYY_MM') "
        "LOOP EXECUTE format('DROP TABLE %I', c); END LOOP; END $$"
    )
    thinned = await stage.run(children)
    async with stage.factory() as opened:
        await MaintainAiUsage(
            SqlAlchemyUsageRepository(opened), SqlAlchemyUnitOfWork(opened)
        ).execute()

    assert before == [(4,)]
    assert thinned == [(1,)]
    assert await stage.run(children) == [(4,)]


async def test_the_job_also_keeps_the_chat_log_months_ahead(stage: Stage) -> None:
    children = (
        "SELECT count(*) FROM pg_inherits i JOIN pg_class p ON p.oid = i.inhparent "
        "JOIN pg_namespace n ON n.oid = p.relnamespace "
        "WHERE p.relname = 'messages' AND n.nspname = 'assistant'"
    )
    await stage.run(
        "DO $$ DECLARE c text; BEGIN FOR c IN SELECT c.relname FROM pg_class c "
        "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'assistant' "
        "AND c.relname ~ '^messages_[0-9]{4}_[0-9]{2}$' AND c.relname > "
        "'messages_' || to_char(now() AT TIME ZONE 'UTC', 'YYYY_MM') "
        "LOOP EXECUTE format('DROP TABLE assistant.%I', c); END LOOP; END $$"
    )
    thinned = await stage.run(children)
    async with stage.factory() as opened:
        await MaintainAiUsage(
            SqlAlchemyUsageRepository(opened), SqlAlchemyUnitOfWork(opened)
        ).execute()

    assert thinned == [(1,)]
    assert await stage.run(children) == [(3,)]


async def test_a_real_failure_moves_the_status_and_a_success_lifts_only_down(
    stage: Stage,
) -> None:
    await stage.run(
        "INSERT INTO ai_providers (id, workspace_id, kind, name, key_sealed, key_hint, status, "
        "created_at, updated_at) "
        "VALUES (:id, :w, 'openrouter', 'P', '\\x00', '', 'ok', now(), now())",
        id=PROVIDER,
        w=stage.workspace.value,
    )

    async def status() -> object:
        return (await stage.run("SELECT status FROM ai_providers"))[0][0]

    await stage.ledger.provider_failed(PROVIDER, ProviderFailure.PROVIDER_DOWN)
    down = await status()
    await stage.ledger.provider_succeeded(PROVIDER)
    lifted = await status()
    await stage.ledger.provider_failed(PROVIDER, ProviderFailure.INSUFFICIENT_FUNDS)
    await stage.ledger.provider_succeeded(PROVIDER)
    unfunded = await status()
    await stage.ledger.provider_failed(PROVIDER, ProviderFailure.INVALID_KEY)

    assert (down, lifted, unfunded, await status()) == ("down", "ok", "unfunded", "invalid")
    assert (await stage.run("SELECT last_used_at IS NOT NULL FROM ai_providers")) == [(True,)]
