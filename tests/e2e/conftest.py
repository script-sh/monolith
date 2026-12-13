from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING

import httpx
import pytest
from redis import Redis
from sqlalchemy import create_engine, text

from src.app.application.common.ports.event_bus import EventBus
from src.app.application.common.ports.task_queue import TaskStore
from src.app.bootstrap import create_app
from src.app.core.config.settings import GenerationSettings
from src.app.worker.registry import task_registry
from src.app.worker.runner import Worker, WorkerConfig
from tests.conftest import seed_system_rows, settings_for

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable, Iterator

    from fastapi import FastAPI


@pytest.fixture
def app(migrated_url: str, redis_endpoint: tuple[str, int]) -> FastAPI:
    """Redis is flushed alongside the tables. Throttle state that survived between tests
    would make whichever login test ran sixth fail, intermittently and confusingly."""
    engine = create_engine(migrated_url)
    try:
        with engine.begin() as connection:
            connection.execute(
                text("TRUNCATE refresh_tokens, users, organizations RESTART IDENTITY CASCADE")
            )
            connection.execute(text("TRUNCATE tasks"))
            # CASCADE reaches playbooks, and the truncate takes the migration-seeded ghost
            # with it; without this the purge job aborts in any test that reaches it.
            seed_system_rows(connection)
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


_LINK_TOKEN = re.compile(r"token=([A-Za-z0-9_-]+)")
_SIGN_IN_CODE = re.compile(r"\b(\d{6})\b")
_CONSOLE_SENDER_LOGGER = "src.app.infrastructure.email.console_email_sender"


class Mailbox(logging.Handler):
    """Collects what the console email backend produced.

    A handler on the sender's own logger rather than pytest's caplog, because the app's
    lifespan calls configure_logging(), which clears the root logger's handlers and would
    throw caplog's away with them.
    """

    def __init__(self) -> None:
        super().__init__(level=logging.INFO)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())

    @property
    def links(self) -> list[str]:
        return [token for message in self.messages for token in _LINK_TOKEN.findall(message)]

    @property
    def codes(self) -> list[str]:
        return [
            code
            for message in self.messages
            if "sign-in code" in message
            for code in _SIGN_IN_CODE.findall(message)
        ]

    def last_code(self) -> str:
        assert self.codes, f"no sign-in code was mailed; captured:\n{self.messages}"
        return self.codes[-1]

    def last_token(self) -> str:
        assert self.links, f"no link was mailed; captured:\n{self.messages}"
        return self.links[-1]


@pytest.fixture
def mailbox() -> Iterator[Mailbox]:
    handler = Mailbox()
    logger = logging.getLogger(_CONSOLE_SENDER_LOGGER)
    logger.addHandler(handler)
    try:
        yield handler
    finally:
        logger.removeHandler(handler)


EMAIL = "user@example.com"
PASSWORD = "correct-horse"
USERNAME = "marat"
AUTH = "/api/v1/auth"
ME = "/api/v1/users/me"


def registration(**overrides: object) -> dict[str, object]:
    """One place builds the payload, so a new required field lands in every e2e test."""
    return {"email": EMAIL, "password": PASSWORD, "username": USERNAME} | overrides


async def make_public(client: httpx.AsyncClient, headers: dict[str, str], playbook_id: str) -> None:
    """A playbook is created private; a test about a public one opens it the way a person does."""
    opened = await client.patch(
        f"/api/v1/playbooks/{playbook_id}/access", headers=headers, json={"visibility": "public"}
    )
    assert opened.status_code == 200, opened.text


@pytest.fixture
def age_revocations(migrated_url: str) -> Callable[[int], None]:
    """Backdates every revocation so the rotation grace window has demonstrably passed.

    A genuine replay is only distinguishable from two tabs racing by elapsed time, and
    an HTTP test cannot wait ten seconds to prove it.
    """

    def shift(seconds: int) -> None:
        engine = create_engine(migrated_url)
        try:
            with engine.begin() as connection:
                connection.execute(
                    text(
                        "UPDATE refresh_tokens SET revoked_at = revoked_at - "
                        "make_interval(secs => :seconds) WHERE revoked_at IS NOT NULL"
                    ),
                    {"seconds": seconds},
                )
        finally:
            engine.dispose()

    return shift


GENERATING_DAILY_LIMIT = 3


@pytest.fixture
def generating_app(app: FastAPI, migrated_url: str, redis_endpoint: tuple[str, int]) -> FastAPI:
    host, port = redis_endpoint
    settings = settings_for(migrated_url, redis_host=host, redis_port=port)
    return create_app(
        settings.model_copy(
            update={
                "generation": GenerationSettings(
                    _env_file=None,
                    GENERATION_PROVIDER="fake",
                    GENERATION_DAILY_LIMIT=GENERATING_DAILY_LIMIT,
                )
            }
        )
    )


@pytest.fixture
async def generating(generating_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    configured = generating_app
    async with (
        configured.router.lifespan_context(configured),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=configured), base_url="https://testserver"
        ) as opened,
    ):
        yield opened


async def run_queued(app: FastAPI) -> int:
    container = app.state.dishka_container
    worker = Worker(
        container,
        await container.get(TaskStore),
        await container.get(EventBus),
        task_registry(),
        WorkerConfig(),
    )
    return await worker.drain()
