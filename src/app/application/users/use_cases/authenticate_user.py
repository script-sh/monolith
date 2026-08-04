from __future__ import annotations

from typing import TYPE_CHECKING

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
    from src.app.application.users.dto.session_dto import SessionDTO
    from src.app.application.users.services.session_issuer import SessionIssuer
    from src.app.domain.users.repositories.user_repository import UserRepository


class AuthenticateUser:
    """Enumeration-blind: an unknown address, a malformed one, an account with no
    password and a wrong password all cost a hash verification and raise the same error."""

    def __init__(
        self,
        users: UserRepository,
        hasher: PasswordHasher,
        sessions: SessionIssuer,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._users = users
        self._hasher = hasher
        self._sessions = sessions
        self._unit_of_work = unit_of_work

    async def execute(self, email: str, password: str) -> SessionDTO:
        try:
            parsed_email = Email(email)
            raw_password = RawPassword(password)
        except (InvalidEmailError, WeakPasswordError) as exc:
            # Rejecting these as 422 would reveal which inputs are even worth trying.
            await self._hasher.verify_dummy()
            raise InvalidCredentialsError from exc

        user = await self._users.get_by_email(parsed_email)
        if user is None or user.password_hash is None:
            await self._hasher.verify_dummy()
            raise InvalidCredentialsError

        if not await self._hasher.verify(raw_password, user.password_hash):
            raise InvalidCredentialsError

        assert user.id is not None
        session = await self._sessions.issue(user.id)
        await self._unit_of_work.commit()
        return session
