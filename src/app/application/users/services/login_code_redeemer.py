from __future__ import annotations

from typing import TYPE_CHECKING, Final

from src.app.application.common.ports.login_code import LoginCodeUnavailableError
from src.app.core.errors.base import ServiceUnavailableError

if TYPE_CHECKING:
    from src.app.application.common.ports.login_code import LoginCodes
    from src.app.core.config.settings import LoginCodeSettings

_CODE_LENGTH: Final = 6


async def redeem_login_code(
    codes: LoginCodes, settings: LoginCodeSettings, subject: str, code: str
) -> bool:
    """A code that is not six digits cannot be right, and is not sent to the store as a guess:
    it would spend the owner's attempt budget on something that never had a chance."""
    if len(code) != _CODE_LENGTH or not code.isascii() or not code.isdigit():
        return False
    try:
        return await codes.redeem(
            subject,
            code,
            settings.max_attempts,
            max_failures=settings.max_failures_per_account,
            failure_window_seconds=settings.failure_window_seconds,
        )
    except LoginCodeUnavailableError as exc:
        raise ServiceUnavailableError("Sign-in codes are temporarily unavailable.") from exc
