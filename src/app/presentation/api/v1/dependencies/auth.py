from typing import Annotated

from dishka.integrations.fastapi import FromDishka, inject
from fastapi import Depends, Request, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from src.app.application.common.policies.access_policy import Principal
from src.app.application.common.ports.token_denylist import (
    TokenDenylist,
    TokenDenylistUnavailableError,
)
from src.app.application.common.ports.token_service import TokenService
from src.app.application.users.dto.user_dto import UserDTO
from src.app.application.users.use_cases.get_user import GetUser
from src.app.application.workspaces.use_cases import LoadPrincipal
from src.app.core.logging.logger import get_logger
from src.app.domain.users.errors.user_errors import InvalidCredentialsError, UserNotFoundError
from src.app.domain.users.value_objects.user_id import UserId

logger = get_logger(__name__)

# auto_error=False so a missing header raises our own 401 with WWW-Authenticate,
# rather than FastAPI's 403 default.
_bearer = HTTPBearer(auto_error=False, description="Access token")


@inject
async def get_current_user(
    tokens: FromDishka[TokenService],
    denylist: FromDishka[TokenDenylist],
    get_user: FromDishka[GetUser],
    credentials: Annotated[HTTPAuthorizationCredentials | None, Security(_bearer)] = None,
) -> UserDTO:
    """Loads the user on every request rather than trusting the claims, so a deleted
    account stops authenticating immediately instead of at token expiry."""
    if credentials is None:
        raise InvalidCredentialsError
    claims = tokens.decode_access(credentials.credentials)

    # Deliberately fails open: refusing every authenticated request during a Redis outage
    # would turn a cache blip into a total outage, whereas allowing one leaves exactly the
    # 15-minute window that DESIGN §7 already documents as acceptable.
    try:
        if await denylist.is_blocked(str(claims.jti)):
            raise InvalidCredentialsError
    except TokenDenylistUnavailableError:
        logger.warning("Token denylist unavailable; a revoked access token may still be honoured")

    try:
        return await get_user.execute(claims.user_id)
    except UserNotFoundError as exc:
        raise InvalidCredentialsError from exc


CurrentUser = Annotated[UserDTO, Depends(get_current_user)]


@inject
async def get_current_principal(user: CurrentUser, load: FromDishka[LoadPrincipal]) -> Principal:
    """The caller with its role in every workspace, read fresh for this request
    (WORKSPACES_SPEC K5)."""
    return await load.execute(UserId(user.id))


CurrentPrincipal = Annotated[Principal, Depends(get_current_principal)]


def presented_access_token(request: Request) -> str | None:
    """The raw bearer token, for the endpoints that need to revoke the very credential they
    were called with. Parsed here so the scheme check lives in one place."""
    header = request.headers.get("authorization")
    if not header:
        return None
    scheme, _, token = header.partition(" ")
    return token.strip() or None if scheme.lower() == "bearer" else None
