from __future__ import annotations

from typing import TYPE_CHECKING

from src.app.application.users.dto.session_dto import SessionDTO
from src.app.domain.users.errors.user_errors import (
    InvalidCredentialsError,
    InvalidEmailError,
    WeakPasswordError,
)
from src.app.domain.users.value_objects.email import Email
from src.app.domain.users.value_objects.password import RawPassword

if TYPE_CHECKING:
    from src.app.application.common.ports.password_hasher import PasswordHasher
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.application.users.dto.session_dto import MfaChallengeDTO
    from src.app.application.users.services.account_mailer import AccountMailer
    from src.app.application.users.services.auth_throttle import AuthThrottle
    from src.app.application.users.services.second_factor import SecondFactor
    from src.app.domain.users.repositories.user_repository import UserRepository


class AuthenticateUser:
    """Enumeration-blind: an unknown address, a malformed one, an account with no
    password and a wrong password all cost a hash verification and raise the same error.

    Failures are recorded for addresses that do not exist as well, or the eventual 429
    would reveal which ones do."""

    def __init__(
        self,
        users: UserRepository,
        hasher: PasswordHasher,
        second_factor: SecondFactor,
        throttle: AuthThrottle,
        mailer: AccountMailer,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._users = users
        self._hasher = hasher
        self._second_factor = second_factor
        self._throttle = throttle
        self._mailer = mailer
        self._unit_of_work = unit_of_work

    async def _offer_reactivation(self, email: Email) -> None:
        """A deactivated account cannot be told apart from an unknown one in the response, so
        the offer travels by email instead - it reaches only whoever holds the mailbox, which
        is a stronger proof of ownership than the password would have been."""
        deactivated = await self._users.find_deactivated_by_email(email)
        if deactivated is None:
            return
        await self._mailer.send_reactivation(deactivated)

    async def execute(
        self,
        email: str,
        password: str,
        *,
        client_ip: str | None = None,
        user_agent: str | None = None,
    ) -> SessionDTO | MfaChallengeDTO:
        try:
            parsed_email = Email(email)
            raw_password = RawPassword(password)
        except (InvalidEmailError, WeakPasswordError) as exc:
            # Rejecting these as 422 would reveal which inputs are even worth trying.
            await self._throttle.check_login(client_ip=client_ip, email=None)
            await self._hasher.verify_dummy()
            raise InvalidCredentialsError from exc

        await self._throttle.check_login(client_ip=client_ip, email=parsed_email)

        user = await self._users.get_by_email(parsed_email)
        if user is None or user.password_hash is None:
            await self._hasher.verify_dummy()
            await self._throttle.record_login_failure(email=parsed_email, client_ip=client_ip)
            await self._offer_reactivation(parsed_email)
            raise InvalidCredentialsError

        if not await self._hasher.verify(raw_password, user.password_hash):
            await self._throttle.record_login_failure(email=parsed_email, client_ip=client_ip)
            raise InvalidCredentialsError

        assert user.id is not None
        session = await self._second_factor.sign_in(
            user, user_agent=user_agent, client_ip=client_ip
        )
        if isinstance(session, SessionDTO):
            # Not on a challenge: the failures are cleared by the second factor passing, or a
            # password holder could reset the block between rounds of guessed codes (M4).
            await self._throttle.clear_login_failures(email=parsed_email, client_ip=client_ip)
        await self._unit_of_work.commit()
        return session
