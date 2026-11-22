from __future__ import annotations

from typing import TYPE_CHECKING

from src.app.application.common.ports.one_time_token import TokenPurpose
from src.app.domain.users.errors.user_errors import (
    InvalidUserIdError,
    InvalidVerificationTokenError,
)
from src.app.domain.users.value_objects.user_id import UserId

if TYPE_CHECKING:
    from src.app.application.common.ports.one_time_token import OneTimeTokens
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.application.users.services.account_mailer import AccountMailer
    from src.app.application.users.services.auth_throttle import AuthThrottle
    from src.app.application.users.services.first_verification import FirstVerification
    from src.app.domain.users.repositories.user_repository import UserRepository


class RequestEmailVerification:
    def __init__(
        self, users: UserRepository, mailer: AccountMailer, throttle: AuthThrottle
    ) -> None:
        self._users = users
        self._mailer = mailer
        self._throttle = throttle

    async def execute(self, user_id: UserId, *, client_ip: str | None = None) -> None:
        """Silent when already verified, so a repeat press cannot be used to send mail
        indefinitely to an address that has nothing left to prove."""
        await self._throttle.check_email_dispatch(client_ip=client_ip)
        user = await self._users.get_by_id(user_id)
        if user is None or user.is_email_verified:
            return
        await self._mailer.send_email_verification(user)


class ConfirmEmailVerification:
    def __init__(
        self,
        users: UserRepository,
        tokens: OneTimeTokens,
        first_verification: FirstVerification,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._users = users
        self._first_verification = first_verification
        self._tokens = tokens
        self._unit_of_work = unit_of_work

    async def execute(self, token: str) -> None:
        subject = await self._tokens.consume(TokenPurpose.EMAIL_VERIFICATION, token)
        if subject is None:
            raise InvalidVerificationTokenError

        user = await self._users.get_by_id(_parsed_subject(subject))
        if user is None:
            raise InvalidVerificationTokenError
        await self._first_verification.apply(user, by_emailed_code=False)
        await self._users.update(user)
        await self._unit_of_work.commit()


def _parsed_subject(subject: str) -> UserId:
    """A stored subject we cannot read is a corrupt entry, not a server fault."""
    try:
        return UserId(int(subject))
    except (TypeError, ValueError, InvalidUserIdError) as exc:
        raise InvalidVerificationTokenError from exc
