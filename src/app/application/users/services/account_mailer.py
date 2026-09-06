from __future__ import annotations

from typing import TYPE_CHECKING, Final

from src.app.application.common.ports.cache import CacheUnavailableError
from src.app.application.common.ports.email_sender import EmailDeliveryError
from src.app.application.common.ports.one_time_token import TokenPurpose
from src.app.core.logging.logger import get_logger

if TYPE_CHECKING:
    from src.app.application.common.ports.cache import Cache
    from src.app.application.common.ports.email_sender import EmailSender
    from src.app.application.common.ports.one_time_token import OneTimeTokens
    from src.app.core.config.settings import EmailSettings, TokenTtlSettings
    from src.app.domain.users.entities.user import User

logger = get_logger(__name__)

_COOLDOWN: Final = "cool:{}:{}"

_VERIFY_SUBJECT: Final = "Confirm your email address"
_VERIFY_BODY: Final = """Confirm your address to finish setting up your account:

{link}

The link expires in {hours} hour(s). If you did not create an account, ignore this email.
"""

_RESET_SUBJECT: Final = "Reset your password"
_RESET_BODY: Final = """Use this link to choose a new password:

{link}

The link expires in {hours} hour(s). If you did not ask for this, ignore this email - your
current password still works and nobody has been told whether this address is registered.
"""


_REACTIVATE_SUBJECT: Final = "Restore your account"
_REACTIVATE_BODY: Final = """Somebody tried to sign in to your deactivated account.

If that was you, this link restores it:

{link}

The link expires in {hours} hour(s). If it was not you, ignore this email - the account
stays deactivated and will be deleted on schedule.
"""


class AccountMailer:
    """Issues a one-time link and mails it, behind a per-purpose cooldown; a send failure is
    logged rather than raised, so a 500 cannot betray whether an address exists."""

    def __init__(
        self,
        tokens: OneTimeTokens,
        sender: EmailSender,
        cache: Cache,
        email_settings: EmailSettings,
        ttls: TokenTtlSettings,
    ) -> None:
        self._tokens = tokens
        self._sender = sender
        self._cache = cache
        self._email = email_settings
        self._ttls = ttls

    async def send_email_verification(self, user: User) -> None:
        await self._deliver(
            user,
            purpose=TokenPurpose.EMAIL_VERIFICATION,
            ttl_seconds=self._ttls.email_verification_seconds,
            path="/verify-email",
            subject=_VERIFY_SUBJECT,
            template=_VERIFY_BODY,
        )

    async def send_password_reset(self, user: User) -> None:
        await self._deliver(
            user,
            purpose=TokenPurpose.PASSWORD_RESET,
            ttl_seconds=self._ttls.password_reset_seconds,
            path="/reset-password",
            subject=_RESET_SUBJECT,
            template=_RESET_BODY,
        )

    async def send_reactivation(self, user: User) -> None:
        await self._deliver(
            user,
            purpose=TokenPurpose.ACCOUNT_REACTIVATION,
            ttl_seconds=self._ttls.reactivation_seconds,
            path="/reactivate",
            subject=_REACTIVATE_SUBJECT,
            template=_REACTIVATE_BODY,
        )

    async def _deliver(
        self,
        user: User,
        *,
        purpose: TokenPurpose,
        ttl_seconds: int,
        path: str,
        subject: str,
        template: str,
    ) -> None:
        if user.id is None:
            return
        if not await self._claim_cooldown(purpose, user):
            logger.info("Suppressed a %s mail still inside its cooldown", purpose.value)
            return

        token = await self._tokens.issue(purpose, str(user.id.value), ttl_seconds)
        link = f"{self._email.public_base_url}{path}?token={token}"
        body = template.format(link=link, hours=max(1, ttl_seconds // 3600))
        try:
            await self._sender.send(to=str(user.email), subject=subject, body=body)
        except EmailDeliveryError:
            logger.warning("Could not deliver a %s mail", purpose.value, exc_info=True)

    async def _claim_cooldown(self, purpose: TokenPurpose, user: User) -> bool:
        """Fails open: a cache outage must not block a password reset, which is the one
        route a locked-out user has left."""
        key = _COOLDOWN.format(purpose.value, user.id.value if user.id else "0")
        try:
            return await self._cache.increment(key, self._ttls.send_cooldown_seconds) == 1
        except CacheUnavailableError:
            logger.warning("Cache unavailable; sending %s mail without a cooldown", purpose.value)
            return True
