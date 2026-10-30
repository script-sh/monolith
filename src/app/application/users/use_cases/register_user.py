from __future__ import annotations

from typing import TYPE_CHECKING

from src.app.core.errors.base import AppError, ConflictError, ConflictingFieldsError
from src.app.domain.users.entities.user import User
from src.app.domain.users.errors.user_errors import EmailAlreadyTakenError
from src.app.domain.users.value_objects.email import Email
from src.app.domain.users.value_objects.password import RawPassword
from src.app.domain.users.value_objects.username import Username
from src.app.domain.workspaces.entities import Membership, Workspace
from src.app.domain.workspaces.value_objects import Role

if TYPE_CHECKING:
    from src.app.application.common.ports.password_hasher import PasswordHasher
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.application.users.dto.session_dto import SessionDTO
    from src.app.application.users.services.account_mailer import AccountMailer
    from src.app.application.users.services.auth_throttle import AuthThrottle
    from src.app.application.users.services.session_issuer import SessionIssuer
    from src.app.application.users.services.username_policy import UsernamePolicy
    from src.app.domain.users.repositories.user_repository import UserRepository
    from src.app.domain.workspaces.repositories import WorkspaceRepository


class RegisterUser:
    def __init__(
        self,
        users: UserRepository,
        hasher: PasswordHasher,
        sessions: SessionIssuer,
        throttle: AuthThrottle,
        mailer: AccountMailer,
        usernames: UsernamePolicy,
        workspaces: WorkspaceRepository,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._users = users
        self._workspaces = workspaces
        self._hasher = hasher
        self._sessions = sessions
        self._throttle = throttle
        self._mailer = mailer
        self._usernames = usernames
        self._unit_of_work = unit_of_work

    async def _assert_both_available(self, email: Email, username: Username) -> None:
        """Both are checked before raising, so a form with two clashes is corrected once
        rather than over two round trips. The repository still translates the constraint
        violation if a concurrent registration wins the race.
        """
        conflicts: list[AppError] = []
        if await self._users.email_exists(email):
            conflicts.append(EmailAlreadyTakenError())
        try:
            await self._usernames.assert_available(username)
        except ConflictError as conflict:
            conflicts.append(conflict)

        if len(conflicts) == 1:
            raise conflicts[0]
        if conflicts:
            raise ConflictingFieldsError(conflicts)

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

        await self._assert_both_available(parsed_email, parsed_username)

        user = await self._users.add(
            User.register(
                email=parsed_email,
                password_hash=await self._hasher.hash(raw_password),
                username=parsed_username,
            )
        )
        assert user.id is not None
        # In the same transaction as the user: there is no moment at which an account exists
        # without somewhere to keep its playbooks (WORKSPACES_SPEC K4).
        personal = Workspace.personal(user.id, user.created_at)
        await self._workspaces.add(
            personal, Membership(personal.id, user.id, Role.OWNER, personal.created_at)
        )
        session = await self._sessions.issue(user.id, user_agent=user_agent, client_ip=client_ip)
        await self._unit_of_work.commit()
        # After the commit: the account exists whether or not the mail goes out, and the
        # address is unproven until the link is followed.
        await self._mailer.send_email_verification(user)
        return session
