from typing import Annotated

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, Cookie, Request, Response, status

from src.app.application.users.use_cases.authenticate_user import AuthenticateUser
from src.app.application.users.use_cases.logout import Logout
from src.app.application.users.use_cases.logout_everywhere import LogoutEverywhere
from src.app.application.users.use_cases.refresh_session import RefreshSession
from src.app.application.users.use_cases.register_user import RegisterUser
from src.app.core.config.settings import Settings
from src.app.domain.users.errors.user_errors import InvalidRefreshTokenError
from src.app.domain.users.value_objects.user_id import UserId
from src.app.presentation.api.client_ip import resolve_client_ip
from src.app.presentation.api.v1.cookies import clear_refresh_cookie, set_refresh_cookie
from src.app.presentation.api.v1.dependencies.auth import CurrentUser, presented_access_token
from src.app.presentation.api.v1.schemas.auth_schemas import AccessTokenResponse, RefreshRequest
from src.app.presentation.api.v1.schemas.user_schemas import LoginRequest, RegisterRequest

router = APIRouter(prefix="/auth", tags=["auth"], route_class=DishkaRoute)

RefreshCookie = Annotated[str | None, Cookie(alias="refresh_token")]


def _respond_with_session(
    response: Response,
    settings: Settings,
    access_token: str,
    expires_in: int,
    refresh_token: str,
) -> AccessTokenResponse:
    set_refresh_cookie(
        response,
        settings.cookies,
        refresh_token,
        settings.security.refresh_token_ttl_seconds,
    )
    return AccessTokenResponse(access_token=access_token, expires_in=expires_in)


@router.post("/register", status_code=status.HTTP_201_CREATED, summary="Create an account")
async def register(
    request: Request,
    payload: RegisterRequest,
    response: Response,
    register_user: FromDishka[RegisterUser],
    settings: FromDishka[Settings],
) -> AccessTokenResponse:
    session = await register_user.execute(
        email=payload.email,
        password=payload.password,
        username=payload.username,
        client_ip=resolve_client_ip(request, settings.platform.trusted_proxy_hops),
    )
    return _respond_with_session(
        response, settings, session.access_token, session.expires_in, session.refresh_token
    )


@router.post("/login", summary="Exchange credentials for a session")
async def login(
    request: Request,
    payload: LoginRequest,
    response: Response,
    authenticate_user: FromDishka[AuthenticateUser],
    settings: FromDishka[Settings],
) -> AccessTokenResponse:
    session = await authenticate_user.execute(
        email=payload.email,
        password=payload.password,
        client_ip=resolve_client_ip(request, settings.platform.trusted_proxy_hops),
    )
    return _respond_with_session(
        response, settings, session.access_token, session.expires_in, session.refresh_token
    )


@router.post("/refresh", summary="Rotate a refresh token")
async def refresh(
    request: Request,
    response: Response,
    refresh_session: FromDishka[RefreshSession],
    settings: FromDishka[Settings],
    payload: RefreshRequest | None = None,
    refresh_token: RefreshCookie = None,
) -> AccessTokenResponse:
    presented = refresh_token or (payload.refresh_token if payload else None)
    if not presented:
        raise InvalidRefreshTokenError
    session = await refresh_session.execute(
        presented, client_ip=resolve_client_ip(request, settings.platform.trusted_proxy_hops)
    )
    return _respond_with_session(
        response, settings, session.access_token, session.expires_in, session.refresh_token
    )


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT, summary="End the current session")
async def logout(
    request: Request,
    response: Response,
    logout_use_case: FromDishka[Logout],
    settings: FromDishka[Settings],
    payload: RefreshRequest | None = None,
    refresh_token: RefreshCookie = None,
) -> None:
    presented = refresh_token or (payload.refresh_token if payload else None)
    await logout_use_case.execute(presented, presented_access_token(request))
    clear_refresh_cookie(response, settings.cookies)


@router.post("/logout-all", status_code=status.HTTP_204_NO_CONTENT, summary="End every session")
async def logout_all(
    request: Request,
    response: Response,
    current_user: CurrentUser,
    logout_everywhere: FromDishka[LogoutEverywhere],
    settings: FromDishka[Settings],
) -> None:
    await logout_everywhere.execute(UserId(current_user.id), presented_access_token(request))
    clear_refresh_cookie(response, settings.cookies)
