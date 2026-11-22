from __future__ import annotations

from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

from src.app.application.common.ports.email_sender import EmailSender
from src.app.application.common.ports.identity_provider import IdentityProviders
from src.app.application.common.ports.login_code import LoginCodes
from src.app.application.common.ports.script_checker import (
    ScriptChecker,
    ScriptCheckerUnavailableError,
)
from src.app.application.common.ports.token_service import TokenService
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


async def _assert_secrets_for_this_process(app: FastAPI) -> None:
    """The settings classes no longer demand the secrets only the API uses, so the API asks for
    them once, here, and a missing signing key, half an OAuth app or SMTP without a password
    stops the deployment instead of the first request that needs it."""
    container = app.state.dishka_container
    await container.get(TokenService)
    await container.get(LoginCodes)
    await container.get(EmailSender)
    await container.get(IdentityProviders)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    configure_logging()
    await _assert_script_checker(app)
    await _assert_secrets_for_this_process(app)
    logger.info("Application startup complete")
    try:
        yield
    finally:
        # Closing the container disposes the engine pool it owns.
        await app.state.dishka_container.close()
        logger.info("Application shutdown complete")
