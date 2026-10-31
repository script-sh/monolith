"""Where a sign-in meets the second factor (`MFA_SPEC.md`). Every way into an account that starts
a session goes through `sign_in`, so a new way in cannot forget it."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

from src.app.application.common.ports.mfa_challenges import MfaChallengeUnavailableError
from src.app.application.common.ports.secret_box import SecretBoxUnavailableError
from src.app.application.users.dto.session_dto import MfaChallengeDTO
from src.app.core.errors.base import ServiceUnavailableError
from src.app.domain.users.mfa import recovery, totp
from src.app.domain.users.mfa.errors import MfaUnavailableError

if TYPE_CHECKING:
    from src.app.application.common.ports.mfa_challenges import MfaChallenges
    from src.app.application.common.ports.secret_box import SecretBox
    from src.app.application.users.dto.session_dto import SessionDTO
    from src.app.application.users.services.session_issuer import SessionIssuer
    from src.app.domain.users.entities.user import User
    from src.app.domain.users.mfa.repository import MfaRecord, MfaRepository
    from src.app.domain.users.value_objects.user_id import UserId

CHALLENGE_TTL_SECONDS: Final = 300
CHALLENGE_ATTEMPTS: Final = 5


def secret_context(user_id: UserId) -> bytes:
    """Bound into the ciphertext, so a sealed secret copied onto another account opens nowhere."""
    return f"user_mfa:{user_id.value}".encode()


class SecondFactor:
    def __init__(
        self,
        mfa: MfaRepository,
        box: SecretBox,
        challenges: MfaChallenges,
        sessions: SessionIssuer,
    ) -> None:
        self._mfa = mfa
        self._box = box
        self._challenges = challenges
        self._sessions = sessions

    def seal(self, user_id: UserId, secret: bytes) -> bytes:
        try:
            return self._box.seal(secret, secret_context(user_id))
        except SecretBoxUnavailableError as exc:
            raise MfaUnavailableError from exc

    def secret(self, record: MfaRecord) -> bytes:
        try:
            return self._box.open(record.ciphertext, secret_context(record.user_id))
        except SecretBoxUnavailableError as exc:
            raise MfaUnavailableError from exc

    async def accepts(self, record: MfaRecord, code: str) -> bool:
        """An app code or a recovery code, each usable once (M5, M6). Spends it on success, in
        the caller's transaction."""
        now = datetime.now(UTC)
        if recovery.is_recovery_shaped(code):
            return await self._mfa.spend_recovery_code(record.user_id, recovery.digest(code), now)
        step = totp.matching_step(
            self.secret(record),
            code.strip(),
            unix_seconds=now.timestamp(),
            last_step=record.last_step,
        )
        return step is not None and await self._mfa.advance(record.user_id, step)

    async def sign_in(
        self, user: User, *, user_agent: str | None, client_ip: str | None
    ) -> SessionDTO | MfaChallengeDTO:
        assert user.id is not None
        record = await self._mfa.get(user.id)
        if record is None or not record.enabled:
            return await self._sessions.issue(user.id, user_agent=user_agent, client_ip=client_ip)
        # Opened before asking for a code: without the key no code could ever be checked (M2).
        self.secret(record)
        try:
            token = await self._challenges.issue(str(user.id.value), CHALLENGE_TTL_SECONDS)
        except MfaChallengeUnavailableError as exc:
            raise ServiceUnavailableError("Authentication is temporarily unavailable.") from exc
        return MfaChallengeDTO(mfa_token=token, expires_in=CHALLENGE_TTL_SECONDS)
