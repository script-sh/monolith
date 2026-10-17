from __future__ import annotations

from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

from src.app.application.common.ports.script_checker import (
    ScriptChecker,
    ScriptCheckerUnavailableError,
)
from src.app.core.logging.logger import configure_logging, get_logger

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from fastapi import FastAPI

logger = get_logger(__name__)


async def _assert_script_checker(app: FastAPI) -> None:
    """An image built without shellcheck must fail to boot rather than quietly publish
    unchecked scripts. The gate refuses a publish when the checker is unavailable, which is the
    right answer at request time and the wrong one to discover in production - so the same
    question is asked once, here, where it stops the deployment instead of every publish.
    """
    checker = await app.state.dishka_container.get(ScriptChecker)
    try:
        version = await checker.version()
    except ScriptCheckerUnavailableError as cause:
        raise RuntimeError(f"shellcheck is not usable: {cause}") from cause
    logger.info("Script checker ready", extra={"shellcheck_version": version})


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    configure_logging()
    await _assert_script_checker(app)
    logger.info("Application startup complete")
    try:
        yield
    finally:
        # Closing the container disposes the engine pool it owns.
        await app.state.dishka_container.close()
        logger.info("Application shutdown complete")
