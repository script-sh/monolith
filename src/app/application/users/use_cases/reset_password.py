from __future__ import annotations

from typing import TYPE_CHECKING

from src.app.application.common.ports.one_time_token import TokenPurpose
from src.app.domain.users.errors.user_errors import (
    InvalidEmailError,
    InvalidResetTokenError,
)
from src.app.domain.users.value_objects.email import Email
from src.app.domain.users.value_objects.password import RawPassword
from src.app.domain.users.value_objects.user_id import UserId

if TYPE_CHECKING:
    from src.app.application.common.ports.one_time_token import OneTimeTokens
    from src.app.application.common.ports.password_hasher import PasswordHasher
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.application.users.services.account_mailer import AccountMailer
    from src.app.domain.users.repositories.refresh_token_repository import (
        RefreshTokenRepository,
    )
    from src.app.domain.users.repositories.user_repository import UserRepository


class RequestPasswordReset:
    """Enumeration-blind: a malformed address, an unknown one and an account with no
    password all return without a word, so the caller learns nothing either way."""

    def __init__(self, users: UserRepository, mailer: AccountMailer) -> None:
        self._users = users
        self._mailer = mailer

    async def execute(self, email: str) -> None:
        try:
            parsed = Email(email)
        except InvalidEmailError:
            return
        user = await self._users.get_by_email(parsed)
        if user is None or not user.has_password:
            return
        await self._mailer.send_password_reset(user)


class ResetPassword:
    def __init__(
        self,
        users: UserRepository,
        refresh_tokens: RefreshTokenRepository,
        tokens: OneTimeTokens,
        hasher: PasswordHasher,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._users = users
        self._refresh_tokens = refresh_tokens
        self._tokens = tokens
        self._hasher = hasher
        self._unit_of_work = unit_of_work

    async def execute(self, token: str, new_password: str) -> None:
        """Every session dies with the reset. Whoever prompted it may be locked out of an
        account they still hold a live token for, and leaving those alive would defeat the
        point of resetting."""
        raw_password = RawPassword(new_password)
        subject = await self._tokens.consume(TokenPurpose.PASSWORD_RESET, token)
        if subject is None:
            raise InvalidResetTokenError

        user = await self._users.get_by_id(UserId(int(subject)))
        if user is None:
            raise InvalidResetTokenError

        user.change_password(await self._hasher.hash(raw_password))
        await self._users.update(user)
        assert user.id is not None
        await self._refresh_tokens.revoke_all_for_user(user.id)
        await self._unit_of_work.commit()
