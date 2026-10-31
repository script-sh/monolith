from __future__ import annotations

from typing import TYPE_CHECKING, Final

from src.app.application.common.ports.login_code import LoginCodeUnavailableError
from src.app.application.users.dto.session_dto import SessionDTO
from src.app.core.errors.base import ServiceUnavailableError
from src.app.domain.users.errors.user_errors import InvalidCredentialsError, InvalidEmailError
from src.app.domain.users.value_objects.email import Email

if TYPE_CHECKING:
    from src.app.application.common.ports.login_code import LoginCodes
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.application.users.dto.session_dto import MfaChallengeDTO
    from src.app.application.users.services.auth_throttle import AuthThrottle
    from src.app.application.users.services.login_code_mailer import LoginCodeMailer
    from src.app.application.users.services.second_factor import SecondFactor
    from src.app.core.config.settings import LoginCodeSettings
    from src.app.domain.users.repositories.user_repository import UserRepository

_NO_SUCH_SUBJECT: Final = "0"
_CODE_LENGTH: Final = 6


class RequestLoginCode:
    """Enumeration-blind: a malformed address, an unknown one and a deactivated account all
    return without a word. Existing accounts only - creating one from a code needs the
    system-generated handle and the one-time username claim, which is a larger decision."""

    def __init__(
        self, users: UserRepository, mailer: LoginCodeMailer, throttle: AuthThrottle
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
        if user is None:
            return
        try:
            await self._mailer.send(user)
        except LoginCodeUnavailableError as exc:
            raise ServiceUnavailableError("Sign-in codes are temporarily unavailable.") from exc


class LoginWithCode:
    """Enumeration-blind, and spends the same Redis round trip for an address that does not
    exist: against a subject no account can have, so the lookup finds nothing and costs the
    same. Failures go to the counters password login uses, for unknown addresses too, or the
    eventual 429 would reveal which ones exist."""

    def __init__(
        self,
        users: UserRepository,
        codes: LoginCodes,
        second_factor: SecondFactor,
        throttle: AuthThrottle,
        settings: LoginCodeSettings,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._users = users
        self._codes = codes
        self._second_factor = second_factor
        self._throttle = throttle
        self._settings = settings
        self._unit_of_work = unit_of_work

    async def execute(
        self,
        email: str,
        code: str,
        *,
        client_ip: str | None = None,
        user_agent: str | None = None,
    ) -> SessionDTO | MfaChallengeDTO:
        try:
            parsed = Email(email)
        except InvalidEmailError as exc:
            await self._throttle.check_login(client_ip=client_ip, email=None)
            await self._redeem(_NO_SUCH_SUBJECT, code)
            raise InvalidCredentialsError from exc

        await self._throttle.check_login(client_ip=client_ip, email=parsed)

        user = await self._users.get_by_email(parsed)
        if user is None or user.id is None:
            await self._redeem(_NO_SUCH_SUBJECT, code)
            await self._throttle.record_login_failure(email=parsed)
            raise InvalidCredentialsError

        if not await self._redeem(str(user.id.value), code):
            await self._throttle.record_login_failure(email=parsed)
            raise InvalidCredentialsError

        user.verify_email()
        await self._users.update(user)
        session = await self._second_factor.sign_in(
            user, user_agent=user_agent, client_ip=client_ip
        )
        if isinstance(session, SessionDTO):
            # Not on a challenge: the failures are cleared by the second factor passing, or a
            # password holder could reset the block between rounds of guessed codes (M4).
            await self._throttle.clear_login_failures(email=parsed)
        await self._unit_of_work.commit()
        return session

    async def _redeem(self, subject: str, code: str) -> bool:
        """A code that is not six digits cannot be right, and is not sent to the store as a
        guess: it would spend the owner's attempt budget on something that never had a chance."""
        if len(code) != _CODE_LENGTH or not code.isascii() or not code.isdigit():
            return False
        try:
            return await self._codes.redeem(subject, code, self._settings.max_attempts)
        except LoginCodeUnavailableError as exc:
            raise ServiceUnavailableError("Sign-in codes are temporarily unavailable.") from exc
