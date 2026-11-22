from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from src.app.application.common.ports.one_time_token import TokenPurpose
from src.app.domain.users.errors.user_errors import (
    InvalidEmailError,
    InvalidResetTokenError,
    InvalidUserIdError,
)
from src.app.domain.users.value_objects.email import Email
from src.app.domain.users.value_objects.password import RawPassword
from src.app.domain.users.value_objects.revocation_reason import RevocationReason
from src.app.domain.users.value_objects.user_id import UserId

if TYPE_CHECKING:
    from src.app.application.common.ports.one_time_token import OneTimeTokens
    from src.app.application.common.ports.password_hasher import PasswordHasher
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.application.users.services.access_revoker import AccessRevoker
    from src.app.application.users.services.account_mailer import AccountMailer
    from src.app.application.users.services.auth_throttle import AuthThrottle
    from src.app.application.users.services.first_verification import FirstVerification
    from src.app.domain.users.repositories.api_token_repository import ApiTokenRepository
    from src.app.domain.users.repositories.refresh_token_repository import (
        RefreshTokenRepository,
    )
    from src.app.domain.users.repositories.user_repository import UserRepository


class RequestPasswordReset:
    """Enumeration-blind: a malformed address, an unknown one and an account with no
    password all return without a word, so the caller learns nothing either way."""

    def __init__(
        self, users: UserRepository, mailer: AccountMailer, throttle: AuthThrottle
    ) -> None:
        self._users = users
        self._mailer = mailer
        self._throttle = throttle

    async def execute(self, email: str, *, client_ip: str | None = None) -> None:
        await self._throttle.check_email_dispatch(client_ip=client_ip)
        try:
            parsed = Email(email)
        except InvalidEmailError:
            return
        user = await self._users.get_by_email(parsed)
        # An account opened through a provider has no password, and this link is how it sets
        # one (`OAUTH_SPEC.md` O11). Only with a verified address: the ghost has neither, and
        # must never be given a way in.
        if user is None or not (user.has_password or user.is_email_verified):
            return
        await self._mailer.send_password_reset(user)


class ResetPassword:
    def __init__(
        self,
        users: UserRepository,
        refresh_tokens: RefreshTokenRepository,
        tokens: OneTimeTokens,
        hasher: PasswordHasher,
        access_revoker: AccessRevoker,
        first_verification: FirstVerification,
        api_tokens: ApiTokenRepository,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._users = users
        self._first_verification = first_verification
        self._api_tokens = api_tokens
        self._refresh_tokens = refresh_tokens
        self._tokens = tokens
        self._hasher = hasher
        self._access_revoker = access_revoker
        self._unit_of_work = unit_of_work

    async def execute(self, token: str, new_password: str) -> None:
        """Every session dies: refresh tokens are revoked and access tokens issued before
        now are refused, or a reset would leave the very holder it was meant to lock out. So do
        the personal access tokens (D24): a reset arrives unauthenticated, usually because the
        account is thought to be in somebody else's hands, and a token is a credential that
        outlives every session. A password *change* leaves them: it needs the current password,
        which a thief of an access token lacks, and revoking would break the owner's pipelines
        at every routine rotation. A reset of an account whose address was never verified also
        removes what was attached before the mailbox was proven (D23); the link proves it."""
        raw_password = RawPassword(new_password)
        subject = await self._tokens.consume(TokenPurpose.PASSWORD_RESET, token)
        if subject is None:
            raise InvalidResetTokenError

        user = await self._users.get_by_id(_parsed_subject(subject))
        if user is None:
            raise InvalidResetTokenError

        await self._first_verification.apply(user, by_emailed_code=False)
        user.change_password(await self._hasher.hash(raw_password))
        await self._users.update(user)
        assert user.id is not None
        await self._api_tokens.revoke_all(user.id, datetime.now(UTC))
        await self._refresh_tokens.revoke_all_for_user(user.id, RevocationReason.LOGOUT)
        await self._access_revoker.revoke_all_for(user.id)
        await self._unit_of_work.commit()


def _parsed_subject(subject: str) -> UserId:
    """A stored subject we cannot read is a corrupt entry, not a server fault."""
    try:
        return UserId(int(subject))
    except (TypeError, ValueError, InvalidUserIdError) as exc:
        raise InvalidResetTokenError from exc
