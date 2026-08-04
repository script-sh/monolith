from __future__ import annotations

from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

from src.app.core.logging.logger import configure_logging, get_logger

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from fastapi import FastAPI

logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    configure_logging()
    logger.info("Application startup complete")
    try:
        yield
    finally:
        # Closing the container disposes the engine pool it owns.
        await app.state.dishka_container.close()
        logger.info("Application shutdown complete")
