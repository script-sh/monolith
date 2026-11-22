from __future__ import annotations

import asyncio
import contextlib
import logging
import signal
import sys
from typing import TYPE_CHECKING, Final

import httpx
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg import AsyncConnection
from psycopg.rows import DictRow, dict_row
from psycopg_pool import AsyncConnectionPool
from redis.asyncio import Redis

from src.app.assistant.gateway import ModelGateway
from src.app.assistant.health import serve_health
from src.app.assistant.roster import ROSTER
from src.app.assistant.runner import TurnRunner
from src.app.assistant.settings import AssistantProcessSettings
from src.app.assistant.signals import Signals
from src.app.assistant.store import Store
from src.app.assistant.worker import Worker

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

SCHEMA: Final = "assistant"
CHECKPOINT_TABLES: Final = ("checkpoints", "checkpoint_blobs", "checkpoint_writes")
SEARCH_PATH: Final = "-c search_path=assistant"
LOG_FORMAT: Final = "%(asctime)s %(levelname)-8s %(name)s: %(message)s"


def configure_logging() -> None:
    logging.basicConfig(level=logging.INFO, format=LOG_FORMAT, stream=sys.stdout, force=True)
    for noisy in ("httpx", "httpx2", "httpcore", "mcp"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


@contextlib.asynccontextmanager
async def open_pool(
    settings: AssistantProcessSettings,
) -> AsyncIterator[AsyncConnectionPool[AsyncConnection[DictRow]]]:
    pool: AsyncConnectionPool[AsyncConnection[DictRow]] = AsyncConnectionPool(
        settings.conninfo(),
        min_size=settings.pool_size,
        max_size=settings.pool_size + settings.pool_overflow,
        kwargs={
            "autocommit": True,
            "row_factory": dict_row,
            "prepare_threshold": None,
            "options": SEARCH_PATH,
        },
        open=False,
    )
    await pool.open(wait=True, timeout=30)
    try:
        yield pool
    finally:
        await pool.close()


async def setup(settings: AssistantProcessSettings) -> None:
    async with await AsyncConnection.connect(
        settings.conninfo(owner=True),
        autocommit=True,
        prepare_threshold=None,
        row_factory=dict_row,
        options=SEARCH_PATH,
    ) as connection:
        await AsyncPostgresSaver(connection).setup()
        role = settings.user
        found = await (
            await connection.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,))
        ).fetchone()
        if found is None:
            logging.getLogger(__name__).warning("Role %s does not exist; grants skipped", role)
            return
        tables = ", ".join(f"{SCHEMA}.{table}" for table in CHECKPOINT_TABLES)
        quoted = '"' + role.replace('"', '""') + '"'
        await connection.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {tables} TO {quoted}")


async def serve(settings: AssistantProcessSettings) -> None:
    if settings.key is None:
        raise SystemExit("ASSISTANT_KEY is not set; the assistant cannot unseal its key.")
    # A publish to a Redis that hangs must fail rather than stall the turn that announces it.
    redis = Redis.from_url(
        settings.redis_url,
        socket_timeout=0.5,
        socket_connect_timeout=1,
        health_check_interval=30,
    )
    signals = Signals(redis)
    async with (
        open_pool(settings) as pool,
        httpx.AsyncClient(timeout=settings.model_timeout_seconds) as http,
    ):
        saver = AsyncPostgresSaver(pool)
        store = Store(pool)
        gateway = ModelGateway(http, settings.mcp_url)
        runner = TurnRunner(settings, store, saver, gateway, signals, ROSTER)
        worker = Worker(settings, store, saver, runner, signals)
        health = await serve_health(settings.health_port)
        loop = asyncio.get_running_loop()
        for name in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(name, worker.stop)
        try:
            await worker.serve()
        finally:
            health.close()
            await signals.close()


def main(argv: list[str]) -> None:
    configure_logging()
    command = argv[1] if len(argv) > 1 else "serve"
    settings = AssistantProcessSettings()
    if command == "serve":
        asyncio.run(serve(settings))
    elif command == "setup":
        asyncio.run(setup(settings))
    else:
        raise SystemExit(f"unknown command {command!r}; use serve or setup")
