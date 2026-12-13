from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fastapi import Response

    from src.app.core.config.settings import CookieSettings


def set_refresh_cookie(
    response: Response, settings: CookieSettings, token: str, max_age_seconds: int
) -> None:
    response.set_cookie(
        key=settings.name,
        value=token,
        max_age=max_age_seconds,
        httponly=True,
        secure=settings.secure,
        samesite=settings.samesite,
        path=settings.path,
        domain=settings.domain,
    )


def clear_refresh_cookie(response: Response, settings: CookieSettings) -> None:
    # Path and domain must match the original, or the browser keeps the old cookie.
    response.delete_cookie(
        key=settings.name,
        httponly=True,
        secure=settings.secure,
        samesite=settings.samesite,
        path=settings.path,
        domain=settings.domain,
    )


OAUTH_STATE_COOKIE = "oauth_state"


def set_oauth_state_cookie(
    response: Response, settings: CookieSettings, state: str, max_age_seconds: int
) -> None:
    """`OAUTH_SPEC.md` O4: next to the refresh cookie, so only the auth routes ever see it."""
    response.set_cookie(
        key=OAUTH_STATE_COOKIE,
        value=state,
        max_age=max_age_seconds,
        httponly=True,
        secure=settings.secure,
        samesite=settings.samesite,
        path=settings.path,
        domain=settings.domain,
    )


def clear_oauth_state_cookie(response: Response, settings: CookieSettings) -> None:
    response.delete_cookie(
        key=OAUTH_STATE_COOKIE,
        httponly=True,
        secure=settings.secure,
        samesite=settings.samesite,
        path=settings.path,
        domain=settings.domain,
    )


HANDOFF_BINDING_COOKIE = "handoff_binding"
HANDOFF_BINDING_PATH = "/api/v1/auth/handoff"
HANDOFF_BINDING_MAX_AGE_SECONDS = 60


def set_handoff_binding_cookie(response: Response, settings: CookieSettings, binding: str) -> None:
    """`AUTH_HARDENING.md` D27: Strict whatever the refresh cookie is configured with, and
    scoped to the two handoff routes, so nothing else ever receives it."""
    response.set_cookie(
        key=HANDOFF_BINDING_COOKIE,
        value=binding,
        max_age=HANDOFF_BINDING_MAX_AGE_SECONDS,
        httponly=True,
        secure=settings.secure,
        samesite="strict",
        path=HANDOFF_BINDING_PATH,
        domain=settings.domain,
    )


def clear_handoff_binding_cookie(response: Response, settings: CookieSettings) -> None:
    response.delete_cookie(
        key=HANDOFF_BINDING_COOKIE,
        httponly=True,
        secure=settings.secure,
        samesite="strict",
        path=HANDOFF_BINDING_PATH,
        domain=settings.domain,
    )
