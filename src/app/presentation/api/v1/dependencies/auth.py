from typing import Annotated

from dishka.integrations.fastapi import FromDishka, inject
from fastapi import Depends, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from src.app.application.common.ports.token_service import TokenService
from src.app.application.users.dto.user_dto import UserDTO
from src.app.application.users.use_cases.get_user import GetUser
from src.app.domain.users.errors.user_errors import InvalidCredentialsError, UserNotFoundError

# auto_error=False so a missing header raises our own 401 with WWW-Authenticate,
# rather than FastAPI's 403 default.
_bearer = HTTPBearer(auto_error=False, description="Access token")


@inject
async def get_current_user(
    tokens: FromDishka[TokenService],
    get_user: FromDishka[GetUser],
    credentials: Annotated[HTTPAuthorizationCredentials | None, Security(_bearer)] = None,
) -> UserDTO:
    """Loads the user on every request rather than trusting the claims, so a deleted
    account stops authenticating immediately instead of at token expiry."""
    if credentials is None:
        raise InvalidCredentialsError
    claims = tokens.decode_access(credentials.credentials)
    try:
        return await get_user.execute(claims.user_id)
    except UserNotFoundError as exc:
        raise InvalidCredentialsError from exc


CurrentUser = Annotated[UserDTO, Depends(get_current_user)]
