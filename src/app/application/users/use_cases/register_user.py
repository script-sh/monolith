from __future__ import annotations

from typing import TYPE_CHECKING

from src.app.domain.users.entities.user import User
from src.app.domain.users.errors.user_errors import EmailAlreadyTakenError
from src.app.domain.users.value_objects.email import Email
from src.app.domain.users.value_objects.password import RawPassword
from src.app.domain.users.value_objects.username import Username

if TYPE_CHECKING:
    from src.app.application.common.ports.password_hasher import PasswordHasher
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.application.users.dto.session_dto import SessionDTO
    from src.app.application.users.services.account_mailer import AccountMailer
    from src.app.application.users.services.auth_throttle import AuthThrottle
    from src.app.application.users.services.session_issuer import SessionIssuer
    from src.app.application.users.services.username_policy import UsernamePolicy
    from src.app.domain.users.repositories.user_repository import UserRepository


class RegisterUser:
    def __init__(
        self,
        users: UserRepository,
        hasher: PasswordHasher,
        sessions: SessionIssuer,
        throttle: AuthThrottle,
        mailer: AccountMailer,
        usernames: UsernamePolicy,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._users = users
        self._hasher = hasher
        self._sessions = sessions
        self._throttle = throttle
        self._mailer = mailer
        self._usernames = usernames
        self._unit_of_work = unit_of_work

    async def execute(
        self,
        email: str,
        password: str,
        username: str,
        *,
        client_ip: str | None = None,
        user_agent: str | None = None,
    ) -> SessionDTO:
        # First, so an unauthenticated caller cannot spend bcrypt time without a budget.
        await self._throttle.check_register(client_ip=client_ip)

        parsed_email = Email(email)
        parsed_username = Username(username)
        raw_password = RawPassword(password)

        # Pre-checked for a clean 409; the repository still translates the
        # constraint violation if a concurrent registration wins the race.
        if await self._users.email_exists(parsed_email):
            raise EmailAlreadyTakenError
        await self._usernames.assert_available(parsed_username)

        user = await self._users.add(
            User.register(
                email=parsed_email,
                password_hash=await self._hasher.hash(raw_password),
                username=parsed_username,
            )
        )
        assert user.id is not None
        session = await self._sessions.issue(user.id, user_agent=user_agent, client_ip=client_ip)
        await self._unit_of_work.commit()
        # After the commit: the account exists whether or not the mail goes out, and the
        # address is unproven until the link is followed.
        await self._mailer.send_email_verification(user)
        return session
