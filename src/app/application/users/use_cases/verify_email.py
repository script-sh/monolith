from __future__ import annotations

from typing import TYPE_CHECKING

from src.app.application.common.ports.one_time_token import TokenPurpose
from src.app.domain.users.errors.user_errors import InvalidVerificationTokenError
from src.app.domain.users.value_objects.user_id import UserId

if TYPE_CHECKING:
    from src.app.application.common.ports.one_time_token import OneTimeTokens
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.application.users.services.account_mailer import AccountMailer
    from src.app.domain.users.repositories.user_repository import UserRepository


class RequestEmailVerification:
    def __init__(self, users: UserRepository, mailer: AccountMailer) -> None:
        self._users = users
        self._mailer = mailer

    async def execute(self, user_id: UserId) -> None:
        """Silent when already verified, so a repeat press cannot be used to send mail
        indefinitely to an address that has nothing left to prove."""
        user = await self._users.get_by_id(user_id)
        if user is None or user.is_email_verified:
            return
        await self._mailer.send_email_verification(user)


class ConfirmEmailVerification:
    def __init__(
        self,
        users: UserRepository,
        tokens: OneTimeTokens,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._users = users
        self._tokens = tokens
        self._unit_of_work = unit_of_work

    async def execute(self, token: str) -> None:
        subject = await self._tokens.consume(TokenPurpose.EMAIL_VERIFICATION, token)
        if subject is None:
            raise InvalidVerificationTokenError

        user = await self._users.get_by_id(UserId(int(subject)))
        if user is None:
            raise InvalidVerificationTokenError
        user.verify_email()
        await self._users.update(user)
        await self._unit_of_work.commit()
