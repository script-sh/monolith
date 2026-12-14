from __future__ import annotations

from typing import TYPE_CHECKING, Final

from dishka.integrations.fastapi import setup_dishka
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from src.app.core import telemetry
from src.app.core.config.settings import get_settings
from src.app.core.di.container import make_container
from src.app.domain.assistant.audio import MAX_AUDIO_BYTES
from src.app.domain.fleet.inventory import MAX_PACKED_BYTES
from src.app.presentation.api.errors.handlers import register_error_handlers
from src.app.presentation.api.lifespan import lifespan
from src.app.presentation.api.middleware.body_limit import BodySizeLimitMiddleware
from src.app.presentation.api.middleware.request_id import RequestIdMiddleware
from src.app.presentation.api.middleware.security_headers import SecurityHeadersMiddleware
from src.app.presentation.api.v1.router import router as api_router

if TYPE_CHECKING:
    from src.app.core.config.settings import PlatformSettings, Settings


# Every method a browser may send cross-origin. A route using one that is missing here works
# from curl and fails only in the browser, at the preflight - test_cors pins the two together.
TRANSCRIBE_PATH: Final = "/api/v1/assistant/transcribe"
TRANSCRIBE_BODY_LIMIT: Final = MAX_AUDIO_BYTES + 64 * 1024
INVENTORY_PATH: Final = "/api/v1/agent/inventory"
INVENTORY_BODY_LIMIT: Final = MAX_PACKED_BYTES
AUTH_PREFIX: Final = "/api/v1/auth/"
AUTH_BODY_LIMIT: Final = 16 * 1024
CORS_METHODS: Final = ("GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS")


def _add_middleware(app: FastAPI, platform: PlatformSettings) -> None:
    """Starlette wraps in reverse registration order, so the last added is outermost:
    CORS, then request-id, then headers, then host validation, then the body cap.

    CORS is outermost so its headers reach responses the inner layers short-circuit -
    a rejected Host or an oversized body. Without that a browser reports an opaque
    network error instead of the status we actually sent."""
    app.add_middleware(
        BodySizeLimitMiddleware,
        max_bytes=platform.max_request_bytes,
        overrides={TRANSCRIBE_PATH: TRANSCRIBE_BODY_LIMIT, INVENTORY_PATH: INVENTORY_BODY_LIMIT},
        prefix_caps={AUTH_PREFIX: AUTH_BODY_LIMIT},
    )
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(platform.allowed_hosts))
    app.add_middleware(
        SecurityHeadersMiddleware,
        docs_enabled=platform.enable_api_docs,
        hsts_enabled=platform.enable_hsts,
        behind_proxy=platform.trusted_proxy_hops > 0,
    )
    app.add_middleware(RequestIdMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(platform.allowed_origins),
        allow_credentials=True,
        allow_methods=list(CORS_METHODS),
        allow_headers=["Authorization", "Content-Type"],
        max_age=600,
    )


def create_app(settings: Settings | None = None) -> FastAPI:
    resolved = settings or get_settings()
    docs_enabled = resolved.platform.enable_api_docs

    app = FastAPI(
        title="Monolith API",
        lifespan=lifespan,
        docs_url="/docs" if docs_enabled else None,
        redoc_url="/redoc" if docs_enabled else None,
        openapi_url="/openapi.json" if docs_enabled else None,
    )
    register_error_handlers(app)
    app.include_router(api_router)
    _add_middleware(app, resolved.platform)
    provider = telemetry.tracing(telemetry.API, resolved.platform.otel_endpoint)
    if provider is not None:
        telemetry.instrument(provider)
        telemetry.instrument_app(app, provider)
    setup_dishka(make_container(resolved), app)
    return app
