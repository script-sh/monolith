"""Personal access tokens: create (the secret is returned once), list, revoke."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from src.app.core.errors.base import ConflictError, NotFoundError, ValidationError
from src.app.domain.users.entities.api_token import (
    DISPLAY_LENGTH,
    MAX_ACTIVE_TOKENS,
    ApiToken,
    hash_secret,
    new_secret,
)

if TYPE_CHECKING:
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.application.users.services.reauthentication import Reauthentication
    from src.app.domain.users.repositories.api_token_repository import ApiTokenRepository
    from src.app.domain.users.value_objects.user_id import UserId

MAX_NAME_LENGTH = 60


class TokenLimitError(ConflictError):
    code = "token_limit"

    def __init__(self) -> None:
        super().__init__(f"An account may have at most {MAX_ACTIVE_TOKENS} active tokens.")


class TokenNotFoundError(NotFoundError):
    code = "token_not_found"

    def __init__(self) -> None:
        super().__init__("No such active token.")


class InvalidTokenNameError(ValidationError):
    code = "invalid_token_name"
    field = "name"


@dataclass(frozen=True, slots=True)
class ApiTokenDTO:
    id: int
    name: str
    prefix: str
    created_at: datetime
    last_used_at: datetime | None
    revoked_at: datetime | None


@dataclass(frozen=True, slots=True)
class CreatedTokenDTO:
    token: ApiTokenDTO
    secret: str


def _dto(token: ApiToken) -> ApiTokenDTO:
    assert token.id is not None and token.created_at is not None
    return ApiTokenDTO(
        id=token.id,
        name=token.name,
        prefix=token.prefix,
        created_at=token.created_at,
        last_used_at=token.last_used_at,
        revoked_at=token.revoked_at,
    )


class CreateApiToken:
    """The limit is checked without a lock, so two concurrent creations at nineteen can both
    land. Twenty-one tokens cost nothing; serialising every creation to prevent it would."""

    def __init__(
        self,
        tokens: ApiTokenRepository,
        reauthentication: Reauthentication,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._tokens = tokens
        self._reauthentication = reauthentication
        self._unit_of_work = unit_of_work

    async def execute(
        self,
        actor: UserId,
        name: str,
        *,
        password: str | None = None,
        code: str | None = None,
        client_ip: str | None = None,
    ) -> CreatedTokenDTO:
        label = name.strip()
        if not label or len(label) > MAX_NAME_LENGTH:
            raise InvalidTokenNameError(f"A token name is 1 to {MAX_NAME_LENGTH} characters.")
        await self._reauthentication.require(
            actor, password=password, code=code, client_ip=client_ip
        )
        if await self._tokens.count_active(actor) >= MAX_ACTIVE_TOKENS:
            raise TokenLimitError
        secret = new_secret()
        stored = await self._tokens.add(
            ApiToken(
                user_id=actor,
                name=label,
                prefix=secret[:DISPLAY_LENGTH],
                token_hash=hash_secret(secret),
            )
        )
        await self._unit_of_work.commit()
        return CreatedTokenDTO(token=_dto(stored), secret=secret)


class ListApiTokens:
    def __init__(self, tokens: ApiTokenRepository) -> None:
        self._tokens = tokens

    async def execute(self, actor: UserId) -> list[ApiTokenDTO]:
        return [_dto(token) for token in await self._tokens.list_for(actor)]


class RevokeApiToken:
    def __init__(self, tokens: ApiTokenRepository, unit_of_work: UnitOfWork) -> None:
        self._tokens = tokens
        self._unit_of_work = unit_of_work

    async def execute(self, actor: UserId, token_id: int) -> None:
        if not await self._tokens.revoke(actor, token_id, datetime.now(UTC)):
            raise TokenNotFoundError
        await self._unit_of_work.commit()
