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
