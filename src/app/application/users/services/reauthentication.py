"""Proof that the person at the keyboard is the account's owner, asked for before the things a
stolen access token must not be able to do: connect a provider, enrol a second factor, remove a
sign-in method, mint a personal access token (`AUTH_HARDENING.md` D22).

The same proof `ChangePassword` and `DeactivateAccount` ask for - the current password - and, for
an account that has none, what it signs in with: a current authenticator or recovery code, or a
sign-in code mailed to its address (`POST /auth/otp/request`)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from src.app.application.users.services.login_code_redeemer import redeem_login_code
from src.app.domain.users.errors.user_errors import (
    InvalidCredentialsError,
    ReauthenticationRequiredError,
    WeakPasswordError,
)
from src.app.domain.users.value_objects.password import RawPassword

if TYPE_CHECKING:
    from src.app.application.common.ports.login_code import LoginCodes
    from src.app.application.common.ports.password_hasher import PasswordHasher
    from src.app.application.users.services.auth_throttle import AuthThrottle
    from src.app.application.users.services.second_factor import SecondFactor
    from src.app.core.config.settings import LoginCodeSettings
    from src.app.domain.users.entities.user import User
    from src.app.domain.users.mfa.repository import MfaRepository
    from src.app.domain.users.repositories.user_repository import UserRepository
    from src.app.domain.users.value_objects.user_id import UserId


class Reauthentication:
    """A wrong proof is a login failure of the account, like a wrong password at `/login`: the
    holder of a stolen token must not get unlimited guesses here. Sending no proof is not a
    guess and counts for nothing. A spent authenticator code is committed with the caller's
    transaction, as everywhere `SecondFactor.accepts` is used."""

    def __init__(
        self,
        users: UserRepository,
        hasher: PasswordHasher,
        mfa: MfaRepository,
        second_factor: SecondFactor,
        codes: LoginCodes,
        throttle: AuthThrottle,
        settings: LoginCodeSettings,
    ) -> None:
        self._users = users
        self._hasher = hasher
        self._mfa = mfa
        self._second_factor = second_factor
        self._codes = codes
        self._throttle = throttle
        self._settings = settings

    async def require(
        self,
        user_id: UserId,
        *,
        password: str | None,
        code: str | None,
        client_ip: str | None,
    ) -> User:
        user = await self._users.get_by_id(user_id)
        if user is None:
            raise InvalidCredentialsError
        offered = password if user.has_password else code
        if offered is None:
            raise ReauthenticationRequiredError

        await self._throttle.check_account(client_ip=client_ip, email=user.email)
        if not await self._proves(user, offered):
            await self._throttle.record_login_failure(email=user.email, client_ip=client_ip)
            raise InvalidCredentialsError
        return user

    async def _proves(self, user: User, offered: str) -> bool:
        assert user.id is not None
        if user.password_hash is not None:
            try:
                presented = RawPassword(offered)
            except WeakPasswordError:
                return False
            return await self._hasher.verify(presented, user.password_hash)
        record = await self._mfa.get(user.id)
        if record is not None and record.enabled:
            return await self._second_factor.accepts(record, offered)
        return await redeem_login_code(self._codes, self._settings, str(user.id.value), offered)
