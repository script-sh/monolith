"""Turning the second factor on and off, and the second step of a sign-in (`MFA_SPEC.md`)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from src.app.application.common.ports.mfa_challenges import MfaChallengeUnavailableError
from src.app.application.users.services.second_factor import CHALLENGE_ATTEMPTS
from src.app.core.errors.base import ServiceUnavailableError
from src.app.domain.users.errors.user_errors import UserNotFoundError
from src.app.domain.users.mfa import recovery, totp
from src.app.domain.users.mfa.errors import (
    InvalidMfaCodeError,
    MfaAlreadyEnabledError,
    MfaChallengeExpiredError,
    MfaNotEnabledError,
    MfaNotSetUpError,
    WrongMfaCodeError,
)
from src.app.domain.users.value_objects.user_id import UserId

if TYPE_CHECKING:
    from src.app.application.common.ports.mfa_challenges import MfaChallenges
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.application.users.dto.session_dto import SessionDTO
    from src.app.application.users.services.auth_throttle import AuthThrottle
    from src.app.application.users.services.reauthentication import Reauthentication
    from src.app.application.users.services.second_factor import SecondFactor
    from src.app.application.users.services.session_issuer import SessionIssuer
    from src.app.domain.users.mfa.repository import MfaRecord, MfaRepository
    from src.app.domain.users.repositories.user_repository import UserRepository


@dataclass(frozen=True, slots=True)
class MfaSetup:
    secret: str
    otpauth_uri: str


@dataclass(frozen=True, slots=True)
class MfaStatus:
    enabled: bool
    enabled_at: datetime | None
    recovery_codes_left: int


class ManageMfa:
    """Every change here is made by the signed-in account to itself."""

    def __init__(
        self,
        users: UserRepository,
        mfa: MfaRepository,
        second_factor: SecondFactor,
        reauthentication: Reauthentication,
        throttle: AuthThrottle,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._users = users
        self._mfa = mfa
        self._second_factor = second_factor
        self._reauthentication = reauthentication
        self._throttle = throttle
        self._unit_of_work = unit_of_work

    async def status(self, user_id: UserId) -> MfaStatus:
        record = await self._mfa.get(user_id)
        if record is None or not record.enabled:
            return MfaStatus(enabled=False, enabled_at=None, recovery_codes_left=0)
        return MfaStatus(
            enabled=True,
            enabled_at=record.enabled_at,
            recovery_codes_left=await self._mfa.recovery_codes_left(user_id),
        )

    async def setup(
        self,
        user_id: UserId,
        *,
        password: str | None = None,
        code: str | None = None,
        client_ip: str | None = None,
    ) -> MfaSetup:
        """M3: pending until confirmed, and replaced by a second setup. M10: on proof of
        ownership, since the secret shown here is a second factor the holder of a stolen access
        token would keep for good."""
        user = await self._users.get_by_id(user_id)
        if user is None:
            raise UserNotFoundError
        await self._reauthentication.require(
            user_id, password=password, code=code, client_ip=client_ip
        )
        record = await self._mfa.get(user_id)
        if record is not None and record.enabled:
            raise MfaAlreadyEnabledError
        secret = totp.new_secret()
        await self._mfa.save_pending(user_id, self._second_factor.seal(user_id, secret))
        await self._unit_of_work.commit()
        return MfaSetup(
            secret=totp.base32(secret),
            otpauth_uri=totp.provisioning_uri(secret, str(user.email)),
        )

    async def enable(self, user_id: UserId, code: str) -> list[str]:
        """Returns the recovery codes; this is the only time they exist in the clear."""
        record = await self._mfa.get(user_id)
        if record is None:
            raise MfaNotSetUpError
        if record.enabled:
            raise MfaAlreadyEnabledError
        step = totp.matching_step(
            self._second_factor.secret(record),
            code.strip(),
            unix_seconds=datetime.now(UTC).timestamp(),
            last_step=None,
        )
        if step is None:
            raise InvalidMfaCodeError
        codes = recovery.new_codes()
        await self._mfa.enable(
            user_id, datetime.now(UTC), step, [recovery.digest(code) for code in codes]
        )
        await self._unit_of_work.commit()
        return codes

    async def disable(self, user_id: UserId, code: str, *, client_ip: str | None = None) -> None:
        """M7: costs possession of the factor."""
        await self._require_code(user_id, await self._enabled(user_id), code, client_ip)
        await self._mfa.delete(user_id)
        await self._unit_of_work.commit()

    async def replace_recovery_codes(
        self, user_id: UserId, code: str, *, client_ip: str | None = None
    ) -> list[str]:
        await self._require_code(user_id, await self._enabled(user_id), code, client_ip)
        codes = recovery.new_codes()
        await self._mfa.replace_recovery_codes(user_id, [recovery.digest(code) for code in codes])
        await self._unit_of_work.commit()
        return codes

    async def _enabled(self, user_id: UserId) -> MfaRecord:
        record = await self._mfa.get(user_id)
        if record is None or not record.enabled:
            raise MfaNotEnabledError
        return record

    async def _require_code(
        self, user_id: UserId, record: MfaRecord, code: str, client_ip: str | None
    ) -> None:
        """M11: a wrong code is a login failure of the account, as at sign-in, and a blocked
        account is not asked: whoever holds a stolen access token gets no unlimited guesses."""
        user = await self._users.get_by_id(user_id)
        if user is None:
            raise UserNotFoundError
        await self._throttle.check_account(client_ip=client_ip, email=user.email)
        if not await self._second_factor.accepts(record, code):
            await self._throttle.record_login_failure(email=user.email, client_ip=client_ip)
            raise InvalidMfaCodeError


class VerifyMfaSignIn:
    """M4: the second step. A wrong code is a login failure of the account and wears the
    challenge down; the right one is spent once, so two racing requests make one session."""

    def __init__(
        self,
        users: UserRepository,
        mfa: MfaRepository,
        challenges: MfaChallenges,
        second_factor: SecondFactor,
        sessions: SessionIssuer,
        throttle: AuthThrottle,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._users = users
        self._mfa = mfa
        self._challenges = challenges
        self._second_factor = second_factor
        self._sessions = sessions
        self._throttle = throttle
        self._unit_of_work = unit_of_work

    async def execute(
        self,
        mfa_token: str,
        code: str,
        *,
        client_ip: str | None = None,
        user_agent: str | None = None,
    ) -> SessionDTO:
        try:
            return await self._verify(mfa_token, code, client_ip=client_ip, user_agent=user_agent)
        except MfaChallengeUnavailableError as exc:
            raise ServiceUnavailableError("Authentication is temporarily unavailable.") from exc

    async def _verify(
        self, mfa_token: str, code: str, *, client_ip: str | None, user_agent: str | None
    ) -> SessionDTO:
        subject = await self._challenges.subject(mfa_token)
        if subject is None:
            await self._throttle.check_login(client_ip=client_ip, email=None)
            raise MfaChallengeExpiredError
        user = await self._users.get_by_id(UserId(int(subject)))
        record = None if user is None else await self._mfa.get(UserId(int(subject)))
        if user is None or user.id is None or record is None or not record.enabled:
            await self._challenges.spend(mfa_token)
            raise MfaChallengeExpiredError

        await self._throttle.check_login(client_ip=client_ip, email=user.email)
        if not await self._second_factor.accepts(record, code):
            await self._challenges.fail(mfa_token, CHALLENGE_ATTEMPTS)
            await self._throttle.record_login_failure(email=user.email, client_ip=client_ip)
            raise WrongMfaCodeError
        if not await self._challenges.spend(mfa_token):
            raise MfaChallengeExpiredError

        await self._throttle.clear_login_failures(email=user.email, client_ip=client_ip)
        session = await self._sessions.issue(user.id, user_agent=user_agent, client_ip=client_ip)
        await self._unit_of_work.commit()
        return session
