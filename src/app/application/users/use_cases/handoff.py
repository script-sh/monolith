"""Carrying a browser's session from the app to Console (`AUTH_HARDENING.md` D27).

A code is single use, lasts a minute, names the refresh row it was minted from and is bound to
the browser that minted it by a cookie script cannot read. Exchanging it issues a session the
way a refresh does, so it carries exactly the authority that browser already held.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final
from uuid import UUID

from src.app.application.common.ports.one_time_token import (
    OneTimeTokenUnavailableError,
    TokenPurpose,
)
from src.app.core.logging.logger import get_logger
from src.app.domain.users.errors.user_errors import (
    ConsoleUnavailableError,
    HandoffAccountMismatchError,
    HandoffUnavailableError,
    InvalidHandoffCodeError,
    InvalidRefreshTokenError,
)
from src.app.domain.users.value_objects.revocation_reason import RevocationReason
from src.app.domain.users.value_objects.token_jti import TokenJti
from src.app.domain.users.value_objects.user_id import UserId
from src.app.domain.workspaces.errors import OrganizationNotFoundError
from src.app.domain.workspaces.organizations import OrganizationId

if TYPE_CHECKING:
    from src.app.application.common.ports.one_time_token import OneTimeTokens
    from src.app.application.common.ports.token_service import TokenService
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.application.users.dto.session_dto import SessionDTO
    from src.app.application.users.services.auth_throttle import AuthThrottle
    from src.app.application.users.services.session_issuer import SessionIssuer
    from src.app.domain.users.entities.refresh_token import RefreshToken
    from src.app.domain.users.repositories.refresh_token_repository import (
        RefreshTokenRepository,
    )
    from src.app.domain.users.repositories.user_repository import UserRepository
    from src.app.domain.workspaces.organizations import OrganizationRepository

logger = get_logger(__name__)

HANDOFF_TTL_SECONDS: Final = 60
MAX_CODE_LENGTH: Final = 128
_BINDING_BYTES: Final = 32
_NO_ORGANIZATION: Final = "-"
_SUBJECT_PARTS: Final = 4


def _digest(binding: str) -> str:
    return hashlib.sha256(binding.encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class HandoffIssued:
    code: str
    binding: str
    expires_in: int
    url: str


@dataclass(frozen=True, slots=True)
class HandoffSession:
    session: SessionDTO
    organization_id: OrganizationId | None


@dataclass(frozen=True, slots=True)
class _Subject:
    user_id: UserId
    refresh_jti: TokenJti
    organization_id: OrganizationId | None
    binding_digest: str


def _parsed(subject: str) -> _Subject:
    """A stored subject we cannot read is a corrupt entry, which the caller sees as a code that
    was never good."""
    parts = subject.split(":")
    if len(parts) != _SUBJECT_PARTS:
        raise InvalidHandoffCodeError
    raw_user, raw_jti, raw_organization, binding_digest = parts
    try:
        organization = (
            None if raw_organization == _NO_ORGANIZATION else OrganizationId(UUID(raw_organization))
        )
        return _Subject(
            UserId(int(raw_user)), TokenJti.parse(raw_jti), organization, binding_digest
        )
    except (ValueError, InvalidRefreshTokenError) as exc:
        raise InvalidHandoffCodeError from exc


class IssueHandoff:
    def __init__(
        self,
        tokens: TokenService,
        refresh_tokens: RefreshTokenRepository,
        organizations: OrganizationRepository,
        one_time_tokens: OneTimeTokens,
        throttle: AuthThrottle,
        console_base_url: str | None,
    ) -> None:
        self._tokens = tokens
        self._refresh_tokens = refresh_tokens
        self._organizations = organizations
        self._one_time_tokens = one_time_tokens
        self._throttle = throttle
        self._console_base_url = console_base_url

    async def execute(
        self,
        user_id: UserId,
        refresh_token: str | None,
        organization_id: OrganizationId | None,
    ) -> HandoffIssued:
        if self._console_base_url is None:
            raise ConsoleUnavailableError
        source = await self._live_source(user_id, refresh_token)
        if (
            organization_id is not None
            and await self._organizations.role_of(organization_id, user_id) is None
        ):
            raise OrganizationNotFoundError
        await self._throttle.check_handoff(user_id=user_id.value)

        binding = secrets.token_urlsafe(_BINDING_BYTES)
        subject = ":".join(
            (
                str(user_id),
                str(source.jti),
                str(organization_id) if organization_id else _NO_ORGANIZATION,
                _digest(binding),
            )
        )
        try:
            code = await self._one_time_tokens.issue(
                TokenPurpose.CONSOLE_HANDOFF, subject, HANDOFF_TTL_SECONDS
            )
        except OneTimeTokenUnavailableError as exc:
            raise HandoffUnavailableError from exc

        fragment = f"code={code}" + (f"&org={organization_id}" if organization_id else "")
        logger.info("auth.handoff_issued user=%s org=%s", user_id, organization_id)
        return HandoffIssued(
            code=code,
            binding=binding,
            expires_in=HANDOFF_TTL_SECONDS,
            url=f"{self._console_base_url}/handoff#{fragment}",
        )

    async def _live_source(self, user_id: UserId, refresh_token: str | None) -> RefreshToken:
        """The cookie proves this request comes from a browser that holds a session, which an
        access token alone, lifted by a script, does not."""
        if not refresh_token:
            raise InvalidRefreshTokenError
        claims = self._tokens.decode_refresh(refresh_token)
        if claims.user_id != user_id:
            raise InvalidRefreshTokenError
        row = await self._refresh_tokens.get(claims.jti)
        if row is None or not row.is_active():
            raise InvalidRefreshTokenError
        return row


class ExchangeHandoff:
    def __init__(
        self,
        tokens: TokenService,
        users: UserRepository,
        refresh_tokens: RefreshTokenRepository,
        sessions: SessionIssuer,
        one_time_tokens: OneTimeTokens,
        throttle: AuthThrottle,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._tokens = tokens
        self._users = users
        self._refresh_tokens = refresh_tokens
        self._sessions = sessions
        self._one_time_tokens = one_time_tokens
        self._throttle = throttle
        self._unit_of_work = unit_of_work

    async def execute(
        self,
        code: str,
        binding: str | None,
        presented_refresh: str | None,
        *,
        client_ip: str | None = None,
        user_agent: str | None = None,
    ) -> HandoffSession:
        await self._throttle.check_refresh(client_ip=client_ip)
        if not binding or not code or len(code) > MAX_CODE_LENGTH:
            # Not consumed: a code is redeemable only with its binding, so leaving it live
            # gains a caller without the cookie nothing, and the real browser can still try.
            raise InvalidHandoffCodeError
        try:
            stored = await self._one_time_tokens.consume(TokenPurpose.CONSOLE_HANDOFF, code)
        except OneTimeTokenUnavailableError as exc:
            raise HandoffUnavailableError from exc
        if stored is None:
            raise InvalidHandoffCodeError
        subject = _parsed(stored)
        if not hmac.compare_digest(_digest(binding), subject.binding_digest):
            raise InvalidHandoffCodeError

        user = await self._users.get_by_id(subject.user_id)
        source = await self._refresh_tokens.get(subject.refresh_jti)
        if user is None or source is None or not source.is_active():
            raise InvalidHandoffCodeError

        presented = await self._presented_session(presented_refresh)
        if presented is not None and presented.user_id != subject.user_id:
            raise HandoffAccountMismatchError
        if presented is not None and presented.jti == source.jti:
            await self._rotate(source)

        session = await self._sessions.issue(
            subject.user_id, user_agent=user_agent, client_ip=client_ip
        )
        await self._unit_of_work.commit()
        logger.info(
            "auth.handoff user=%s org=%s rotated=%s",
            subject.user_id,
            subject.organization_id,
            presented is not None and presented.jti == source.jti,
        )
        return HandoffSession(session, subject.organization_id)

    async def _presented_session(self, refresh_token: str | None) -> RefreshToken | None:
        """The session this browser already holds, if it holds a live one. A dead or garbled
        cookie is nobody's session, so it blocks nothing."""
        if not refresh_token:
            return None
        try:
            claims = self._tokens.decode_refresh(refresh_token)
        except InvalidRefreshTokenError:
            return None
        row = await self._refresh_tokens.get(claims.jti)
        return row if row is not None and row.is_active() else None

    async def _rotate(self, source: RefreshToken) -> None:
        """As `RefreshSession.execute` consumes its row: one conditional update, so a refresh
        racing this exchange leaves exactly one winner."""
        if not await self._refresh_tokens.revoke(source.jti, RevocationReason.ROTATED):
            raise InvalidHandoffCodeError
        await self._refresh_tokens.touch(source.jti, _now())


def _now() -> datetime:
    return datetime.now(UTC)
