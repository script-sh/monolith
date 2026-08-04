from __future__ import annotations

from typing import TYPE_CHECKING

from dishka.integrations.fastapi import setup_dishka
from fastapi import FastAPI

from src.app.core.config.settings import get_settings
from src.app.core.di.container import make_container
from src.app.presentation.api.errors.handlers import register_error_handlers
from src.app.presentation.api.lifespan import lifespan
from src.app.presentation.api.v1.router import router as api_router

if TYPE_CHECKING:
    from src.app.core.config.settings import Settings


def create_app(settings: Settings | None = None) -> FastAPI:
    """Takes settings so tests can build an app against a throwaway database."""
    app = FastAPI(title="Monolith API", lifespan=lifespan)
    register_error_handlers(app)
    app.include_router(api_router)
    setup_dishka(make_container(settings or get_settings()), app)
    return app
