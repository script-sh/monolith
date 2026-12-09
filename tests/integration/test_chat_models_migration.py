from __future__ import annotations

import asyncio
from decimal import Decimal
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

import pytest
from alembic import command
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.app.application.ai.resolve import PlatformModel, ResolveModel
from src.app.domain.workspaces.value_objects import WorkspaceId
from src.app.infrastructure.persistence.sqlalchemy.repositories.ai_assignment_repository import (
    SqlAlchemyAiRouting,
)
from tests.conftest import alembic_config

if TYPE_CHECKING:
    from sqlalchemy import Engine

    from src.app.application.common.ports.ai_models import Route

pytestmark = pytest.mark.integration

BEFORE_CHAT_MODELS = "c2f8a4e6b9d1"


def seed(engine: Engine, plain: UUID, owned: UUID, provider: UUID) -> None:
    with engine.begin() as connection:
        for workspace in (plain, owned):
            connection.execute(
                text("INSERT INTO workspaces (id, kind, name) VALUES (:w, 'organization', 'W')"),
                {"w": workspace},
            )
        connection.execute(
            text(
                "INSERT INTO ai_providers (id, workspace_id, kind, name, key_sealed, key_hint, "
                "created_at, updated_at) VALUES (:p, :w, 'openai', 'P', 'x', '', now(), now())"
            ),
            {"p": provider, "w": owned},
        )
        connection.execute(
            text(
                "INSERT INTO ai_assignments (workspace_id, purpose, provider_id, model, "
                "max_output_tokens, input_usd_per_mtok, output_usd_per_mtok, updated_at) "
                "VALUES (:w, 'agent', :p, 'gpt-unlisted', 2048, 2.5, 10, now())"
            ),
            {"p": provider, "w": owned},
        )
        connection.execute(
            text(
                "INSERT INTO ai_budgets (workspace_id, monthly_usd, updated_at) "
                "VALUES (:w, 5, now())"
            ),
            {"w": owned},
        )


def entries(engine: Engine, workspace: UUID) -> list[tuple[object, ...]]:
    with engine.connect() as connection:
        return [
            tuple(row)
            for row in connection.execute(
                text(
                    "SELECT provider_id IS NULL, model, is_default, max_output_tokens, "
                    "input_usd_per_mtok, output_usd_per_mtok, tool_calling_confirmed "
                    "FROM ai_chat_models WHERE workspace_id = :w ORDER BY is_default DESC"
                ),
                {"w": workspace},
            )
        ]


async def route_of(migrated_url: str, workspace: UUID) -> Route | None:
    engine = create_async_engine(migrated_url)
    try:
        async with async_sessionmaker(engine)() as session:
            resolve = ResolveModel(
                SqlAlchemyAiRouting(session),
                platform=PlatformModel(None, "fake"),
                fallback=True,
                providers_enabled=True,
                agent_fallback=True,
            )
            return await resolve.resolve_chat(WorkspaceId(workspace), None, platform_allowed=True)
    finally:
        await engine.dispose()


def test_the_upgrade_gives_every_workspace_one_default_and_keeps_an_own_model_priced(
    engine: Engine, migrated_url: str
) -> None:
    config = alembic_config(migrated_url)
    plain, owned, provider = uuid4(), uuid4(), uuid4()
    try:
        command.downgrade(config, BEFORE_CHAT_MODELS)
        seed(engine, plain, owned, provider)
        command.upgrade(config, "head")
        plain_rows, owned_rows = entries(engine, plain), entries(engine, owned)
        plain_route = asyncio.run(route_of(migrated_url, plain))
        owned_route = asyncio.run(route_of(migrated_url, owned))
    finally:
        command.upgrade(config, "head")

    assert plain_rows == [(True, None, True, 4096, None, None, False)]
    assert owned_rows == [
        (False, "gpt-unlisted", True, 2048, Decimal("2.5000"), Decimal("10.0000"), True),
        (True, None, False, 4096, None, None, False),
    ]
    assert plain_route is not None
    assert plain_route.provider_id is None
    assert owned_route is not None
    assert (owned_route.model, owned_route.max_output_tokens) == ("gpt-unlisted", 2048)
    assert (owned_route.input_usd_per_mtok, owned_route.output_usd_per_mtok) == (
        Decimal("2.5000"),
        Decimal("10.0000"),
    )
