from __future__ import annotations

from typing import TYPE_CHECKING, Final

from src.app.application.common.ports.cache import CacheUnavailableError
from src.app.application.common.ports.email_sender import EmailDeliveryError
from src.app.core.errors.base import ServiceUnavailableError
from src.app.core.logging.logger import get_logger

if TYPE_CHECKING:
    from src.app.application.common.ports.cache import Cache
    from src.app.application.common.ports.email_sender import EmailSender
    from src.app.application.common.ports.login_code import LoginCodes
    from src.app.core.config.settings import LoginCodeSettings
    from src.app.domain.users.entities.user import User

logger = get_logger(__name__)

_COOLDOWN: Final = "cool:otp:{}"

_SUBJECT: Final = "Your sign-in code"
_BODY: Final = """Your sign-in code is:

{code}

It expires in {minutes} minute(s) and works once. If you did not ask for it, ignore this
email - nobody can sign in without it, and nobody has been told whether this address is
registered.
"""


class LoginCodeMailer:
    """Issues a code and mails it, behind a short per-account cooldown.

    Inside the cooldown **no new code is issued**, not merely no mail sent: issuing would let
    anyone who knows an address keep replacing the owner's pending code. A delivery failure is
    logged rather than raised, so a 500 cannot betray whether an address is registered.
    """

    def __init__(
        self,
        codes: LoginCodes,
        sender: EmailSender,
        cache: Cache,
        settings: LoginCodeSettings,
    ) -> None:
        self._codes = codes
        self._sender = sender
        self._cache = cache
        self._settings = settings

    async def send(self, user: User) -> None:
        if user.id is None:
            return
        subject = str(user.id.value)
        if not await self._claim_cooldown(subject):
            logger.info("Suppressed a sign-in code still inside its cooldown")
            return

        code = await self._codes.issue(subject, self._settings.ttl_seconds)
        body = _BODY.format(code=code, minutes=max(1, self._settings.ttl_seconds // 60))
        try:
            await self._sender.send(to=str(user.email), subject=_SUBJECT, body=body)
        except EmailDeliveryError:
            logger.warning("Could not deliver a sign-in code", exc_info=True)

    async def _claim_cooldown(self, subject: str) -> bool:
        """Fails **closed**, unlike the link cooldown. Failing open would let an outage turn
        this into an unmetered way to replace a stranger's pending code; the per-IP window is
        the only other bound, and it is not per-account."""
        try:
            count = await self._cache.increment(
                _COOLDOWN.format(subject), self._settings.resend_cooldown_seconds
            )
        except CacheUnavailableError as exc:
            raise ServiceUnavailableError("Sign-in codes are temporarily unavailable.") from exc
        return count == 1
