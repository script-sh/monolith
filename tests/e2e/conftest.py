from __future__ import annotations

from typing import TYPE_CHECKING

import httpx
import pytest
from redis import Redis
from sqlalchemy import create_engine, text

from src.app.bootstrap import create_app
from tests.conftest import settings_for

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from fastapi import FastAPI


@pytest.fixture
def app(migrated_url: str, redis_endpoint: tuple[str, int]) -> FastAPI:
    """Redis is flushed alongside the tables. Throttle state that survived between tests
    would make whichever login test ran sixth fail, intermittently and confusingly."""
    engine = create_engine(migrated_url)
    try:
        with engine.begin() as connection:
            connection.execute(text("TRUNCATE refresh_tokens, users RESTART IDENTITY CASCADE"))
    finally:
        engine.dispose()

    host, port = redis_endpoint
    cache = Redis(host=host, port=port)
    try:
        cache.flushdb()
    finally:
        cache.close()

    return create_app(settings_for(migrated_url, redis_host=host, redis_port=port))


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    """An https base URL, because httpx will not send a Secure cookie over http and the
    refresh flow would silently fall back to no credentials."""
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://testserver"
        ) as opened,
    ):
        yield opened


@pytest.fixture
def bare_client(app: FastAPI) -> httpx.AsyncClient:
    """Shares the app but keeps no cookies, for exercising the request-body fallback."""
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://testserver")
