from __future__ import annotations

import dataclasses
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import text

from src.app.application.ai.catalog import RefreshCatalog
from src.app.application.ai.catalog_task import RefreshCatalogTask
from src.app.application.common.ports.ai_models import (
    CatalogUnsupportedError,
    ModelCatalogSource,
    ProviderError,
)
from src.app.domain.ai.catalog import CatalogOutcome, ListedModel, Listing, PriceSource
from src.app.domain.ai.providers import ProviderFailure, ProviderKind, ProviderScope
from src.app.infrastructure.persistence.sqlalchemy.repositories.ai_catalog_repository import (
    SqlAlchemyModelCatalogRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.ai_provider_repository import (
    SqlAlchemyProviderRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.unit_of_work import SqlAlchemyUnitOfWork
from tests._doubles import personal_workspace
from tests.integration._playbook_factory import insert_user
from tests.unit.ai.test_ai_adapters import BOX, KEY, provider

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.ext.asyncio import AsyncSession

    from src.app.domain.ai.providers import Provider

pytestmark = pytest.mark.integration

START = datetime(2026, 12, 1, tzinfo=UTC)


class ScriptedSource(ModelCatalogSource):
    def __init__(self, answer: Listing | Exception) -> None:
        self.answer = answer
        self.keys: list[str] = []

    async def list(self, kind: ProviderKind, endpoint: str, key: str) -> Listing:
        self.keys.append(key)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def workspace_of(found: Provider) -> uuid.UUID:
    assert found.scope.workspace_id is not None
    return found.scope.workspace_id.value


async def stored(session: AsyncSession, kind: ProviderKind = ProviderKind.ANTHROPIC) -> Provider:
    user = await insert_user(session, "catalog@example.com", "catalog")
    found = dataclasses.replace(
        provider(kind), scope=ProviderScope.of_workspace(personal_workspace(user))
    )
    await SqlAlchemyProviderRepository(session).add(found)
    await session.commit()
    return found


def listing(*models: str, complete: bool = True) -> Listing:
    return Listing(tuple(ListedModel(model=model) for model in models), complete)


async def missing(session: AsyncSession) -> dict[str, datetime | None]:
    rows = await session.execute(text("SELECT model, missing_since FROM ai_model_catalog"))
    return {row.model: row.missing_since for row in rows}


async def test_only_a_complete_listing_marks_the_unlisted_missing_and_a_return_clears_it(
    session: AsyncSession,
) -> None:
    found = await stored(session)
    catalog = SqlAlchemyModelCatalogRepository(session)

    await catalog.replace(found.id, listing("a", "b"), START)
    await catalog.replace(found.id, listing("a", complete=False), START + timedelta(hours=1))
    after_partial = await missing(session)
    await catalog.replace(found.id, listing("a"), START + timedelta(hours=2))
    after_complete = await missing(session)
    await catalog.replace(found.id, listing("a", "b"), START + timedelta(hours=3))
    entries = {entry.model: entry for entry in await catalog.for_provider(found.id)}

    assert after_partial == {"a": None, "b": None}
    assert after_complete == {"a": None, "b": START + timedelta(hours=2)}
    assert entries["b"].missing_since is None
    assert entries["b"].first_seen_at == START
    assert entries["b"].last_seen_at == START + timedelta(hours=3)


async def test_a_model_already_missing_keeps_the_day_it_went_missing(
    session: AsyncSession,
) -> None:
    found = await stored(session)
    catalog = SqlAlchemyModelCatalogRepository(session)

    await catalog.replace(found.id, listing("a", "b"), START)
    await catalog.replace(found.id, listing("a"), START + timedelta(days=1))
    await catalog.replace(found.id, listing("a"), START + timedelta(days=2))

    assert (await missing(session))["b"] == START + timedelta(days=1)


async def test_prune_removes_only_rows_missing_before_the_cutoff(session: AsyncSession) -> None:
    found = await stored(session)
    catalog = SqlAlchemyModelCatalogRepository(session)
    await catalog.replace(found.id, listing("old", "recent", "kept"), START)
    await catalog.replace(found.id, listing("recent", "kept"), START + timedelta(days=1))
    await catalog.replace(found.id, listing("kept"), START + timedelta(days=40))

    pruned = await catalog.prune(START + timedelta(days=10))

    assert pruned == 1
    assert set(await missing(session)) == {"recent", "kept"}


async def test_a_refresh_prices_from_the_table_and_records_the_state(
    session: AsyncSession,
) -> None:
    found = await stored(session)
    source = ScriptedSource(listing("claude-opus-5-5", "claude-unknown"))
    refresh = RefreshCatalog(
        SqlAlchemyProviderRepository(session),
        SqlAlchemyModelCatalogRepository(session),
        source,
        BOX,
        SqlAlchemyUnitOfWork(session),
    )

    await refresh.execute(
        RefreshCatalogTask(provider_id=found.id, workspace_id=workspace_of(found))
    )
    catalog = SqlAlchemyModelCatalogRepository(session)
    entries = {entry.model: entry.listed for entry in await catalog.for_provider(found.id)}
    state = await catalog.state(found.id)

    assert source.keys == [KEY]
    assert entries["claude-opus-5-5"].input_usd_per_mtok == Decimal("4.0000")
    assert entries["claude-opus-5-5"].price_source is PriceSource.TABLE
    assert entries["claude-unknown"].price_source is None
    assert state is not None
    assert (state.outcome, state.complete) == (CatalogOutcome.OK, True)


async def test_an_invalid_key_or_no_list_keeps_the_rows_and_records_the_outcome(
    session: AsyncSession,
) -> None:
    found = await stored(session, ProviderKind.OPENAI)
    catalog = SqlAlchemyModelCatalogRepository(session)
    await catalog.replace(found.id, listing("gpt-5"), START)
    await session.commit()

    async def refreshed(answer: Exception) -> tuple[object, ...]:
        await RefreshCatalog(
            SqlAlchemyProviderRepository(session),
            catalog,
            ScriptedSource(answer),
            BOX,
            SqlAlchemyUnitOfWork(session),
        ).execute(RefreshCatalogTask(provider_id=found.id, workspace_id=workspace_of(found)))
        state = await catalog.state(found.id)
        assert state is not None
        status = (await session.execute(text("SELECT status FROM ai_providers"))).scalar_one()
        return state.outcome, state.complete, status, set(await missing(session))

    assert await refreshed(ProviderError(ProviderFailure.INVALID_KEY)) == (
        CatalogOutcome.INVALID_KEY,
        False,
        "invalid",
        {"gpt-5"},
    )
    assert await refreshed(CatalogUnsupportedError()) == (
        CatalogOutcome.UNSUPPORTED,
        False,
        "invalid",
        {"gpt-5"},
    )


async def test_a_rate_limit_raises_for_a_retry_and_writes_nothing(session: AsyncSession) -> None:
    found = await stored(session)
    refresh = RefreshCatalog(
        SqlAlchemyProviderRepository(session),
        SqlAlchemyModelCatalogRepository(session),
        ScriptedSource(ProviderError(ProviderFailure.RATE_LIMITED)),
        BOX,
        SqlAlchemyUnitOfWork(session),
    )

    with pytest.raises(ProviderError):
        await refresh.execute(
            RefreshCatalogTask(provider_id=found.id, workspace_id=workspace_of(found))
        )
    state = await SqlAlchemyModelCatalogRepository(session).state(found.id)

    assert state is not None
    assert (state.refreshed_at, state.outcome) == (None, None)


async def test_a_disabled_provider_is_not_asked(session: AsyncSession) -> None:
    found = await stored(session)
    await session.execute(text("UPDATE ai_providers SET disabled_at = now()"))
    await session.commit()
    source = ScriptedSource(listing("a"))

    await RefreshCatalog(
        SqlAlchemyProviderRepository(session),
        SqlAlchemyModelCatalogRepository(session),
        source,
        BOX,
        SqlAlchemyUnitOfWork(session),
    ).execute(RefreshCatalogTask(provider_id=found.id, workspace_id=workspace_of(found)))

    assert source.keys == []
