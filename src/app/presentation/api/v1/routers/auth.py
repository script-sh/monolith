from contextlib import suppress
from typing import Annotated, Final

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, Cookie, Request, Response, status

from src.app.application.common.ports.token_service import TokenService
from src.app.application.users.dto.session_dto import MfaChallengeDTO, SessionDTO
from src.app.application.users.use_cases.account_lifecycle import ConfirmReactivation
from src.app.application.users.use_cases.authenticate_user import AuthenticateUser
from src.app.application.users.use_cases.change_password import ChangePassword
from src.app.application.users.use_cases.check_email import CheckEmail
from src.app.application.users.use_cases.get_session import GetSession
from src.app.application.users.use_cases.login_with_code import LoginWithCode, RequestLoginCode
from src.app.application.users.use_cases.logout import Logout
from src.app.application.users.use_cases.logout_everywhere import LogoutEverywhere
from src.app.application.users.use_cases.manage_sessions import ListSessions, RevokeSession
from src.app.application.users.use_cases.mfa import VerifyMfaSignIn
from src.app.application.users.use_cases.refresh_session import RefreshSession
from src.app.application.users.use_cases.register_user import RegisterUser
from src.app.application.users.use_cases.reset_password import (
    RequestPasswordReset,
    ResetPassword,
)
from src.app.application.users.use_cases.verify_email import (
    ConfirmEmailVerification,
    RequestEmailVerification,
)
from src.app.core.config.settings import Settings
from src.app.domain.users.errors.user_errors import InvalidRefreshTokenError
from src.app.domain.users.value_objects.token_jti import TokenJti
from src.app.domain.users.value_objects.user_id import UserId
from src.app.presentation.api.client_ip import resolve_client_ip
from src.app.presentation.api.v1.cookies import clear_refresh_cookie, set_refresh_cookie
from src.app.presentation.api.v1.dependencies.auth import CurrentUser, presented_access_token
from src.app.presentation.api.v1.responses import (
    COMMON_ERRORS,
    CONFLICTS,
    MAY_BE_MISSING,
    REJECTS_CREDENTIALS,
    REQUIRES_TOKEN,
    THROTTLED,
    Responses,
)
from src.app.presentation.api.v1.schemas.auth_schemas import (
    AccessTokenResponse,
    EmailCheckResponse,
    EmailSubmission,
    LoginCodeSubmission,
    MfaChallengeResponse,
    MfaVerifyRequest,
    PasswordChangeRequest,
    PasswordResetRequest,
    RefreshRequest,
    SessionResponse,
    SessionStatusResponse,
    TokenSubmission,
)
from src.app.presentation.api.v1.schemas.user_schemas import (
    LoginRequest,
    RegisterRequest,
    UserResponse,
)

router = APIRouter(prefix="/auth", tags=["auth"], route_class=DishkaRoute, responses=COMMON_ERRORS)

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


def _session_or_challenge(
    response: Response, settings: Settings, result: SessionDTO | MfaChallengeDTO
) -> AccessTokenResponse | MfaChallengeResponse:
    """`MFA_SPEC.md` M4: an enrolled account gets a 202 with a challenge and no cookie."""
    if isinstance(result, MfaChallengeDTO):
        response.status_code = status.HTTP_202_ACCEPTED
        return MfaChallengeResponse(mfa_token=result.mfa_token, expires_in=result.expires_in)
    return _respond_with_session(
        response, settings, result.access_token, result.expires_in, result.refresh_token
    )


MFA_CHALLENGE: Final[Responses] = {
    202: {
        "model": MfaChallengeResponse,
        "description": "The account has two-factor sign-in; send a code to `/auth/mfa/verify`.",
    }
}


@router.post(
    "/register",
    responses=CONFLICTS | THROTTLED,
    status_code=status.HTTP_201_CREATED,
    summary="Create an account",
)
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
        user_agent=request.headers.get("user-agent"),
    )
    return _respond_with_session(
        response, settings, session.access_token, session.expires_in, session.refresh_token
    )


@router.post(
    "/login",
    responses=REJECTS_CREDENTIALS | THROTTLED | MFA_CHALLENGE,
    summary="Exchange credentials for a session",
)
async def login(
    request: Request,
    payload: LoginRequest,
    response: Response,
    authenticate_user: FromDishka[AuthenticateUser],
    settings: FromDishka[Settings],
) -> AccessTokenResponse | MfaChallengeResponse:
    result = await authenticate_user.execute(
        email=payload.email,
        password=payload.password,
        client_ip=resolve_client_ip(request, settings.platform.trusted_proxy_hops),
        user_agent=request.headers.get("user-agent"),
    )
    return _session_or_challenge(response, settings, result)


@router.post(
    "/otp/request",
    responses=THROTTLED,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Email a six-digit sign-in code",
)
async def request_login_code(
    request: Request,
    payload: EmailSubmission,
    request_code: FromDishka[RequestLoginCode],
    settings: FromDishka[Settings],
) -> None:
    """Always 202, for the reason `/password/forgot` is: whether the address is registered
    must not be learnable from here. Existing accounts only."""
    await request_code.execute(
        payload.email,
        client_ip=resolve_client_ip(request, settings.platform.trusted_proxy_hops),
    )


@router.post(
    "/otp/verify",
    responses=REJECTS_CREDENTIALS | THROTTLED | MFA_CHALLENGE,
    summary="Exchange an emailed code for a session",
)
async def verify_login_code(
    request: Request,
    payload: LoginCodeSubmission,
    response: Response,
    login_with_code: FromDishka[LoginWithCode],
    settings: FromDishka[Settings],
) -> AccessTokenResponse | MfaChallengeResponse:
    """The same 401 for an unknown address, a malformed code, a wrong one, an expired one and a
    spent one. A code dies after its attempt budget, so guessing is bounded by the code and
    not only by the throttle."""
    result = await login_with_code.execute(
        email=payload.email,
        code=payload.code,
        client_ip=resolve_client_ip(request, settings.platform.trusted_proxy_hops),
        user_agent=request.headers.get("user-agent"),
    )
    return _session_or_challenge(response, settings, result)


@router.post(
    "/mfa/verify",
    responses=REJECTS_CREDENTIALS | THROTTLED,
    summary="Finish a sign-in with a code from the authenticator app",
)
async def verify_mfa(
    request: Request,
    payload: MfaVerifyRequest,
    response: Response,
    verify: FromDishka[VerifyMfaSignIn],
    settings: FromDishka[Settings],
) -> AccessTokenResponse:
    """`401 invalid_mfa_code` leaves the challenge usable for another try; `401
    mfa_challenge_expired` means sign in again. A recovery code works here too."""
    session = await verify.execute(
        payload.mfa_token,
        payload.code,
        client_ip=resolve_client_ip(request, settings.platform.trusted_proxy_hops),
        user_agent=request.headers.get("user-agent"),
    )
    return _respond_with_session(
        response, settings, session.access_token, session.expires_in, session.refresh_token
    )


@router.post(
    "/refresh", responses=REJECTS_CREDENTIALS | THROTTLED, summary="Rotate a refresh token"
)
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
        presented,
        client_ip=resolve_client_ip(request, settings.platform.trusted_proxy_hops),
        user_agent=request.headers.get("user-agent"),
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


@router.post(
    "/logout-all",
    responses=REQUIRES_TOKEN,
    status_code=status.HTTP_204_NO_CONTENT,
    summary="End every session",
)
async def logout_all(
    request: Request,
    response: Response,
    current_user: CurrentUser,
    logout_everywhere: FromDishka[LogoutEverywhere],
    settings: FromDishka[Settings],
) -> None:
    await logout_everywhere.execute(UserId(current_user.id), presented_access_token(request))
    clear_refresh_cookie(response, settings.cookies)


@router.post(
    "/verify-email/request",
    responses=REQUIRES_TOKEN | THROTTLED,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Send a verification link",
)
async def request_email_verification(
    request: Request,
    current_user: CurrentUser,
    request_verification: FromDishka[RequestEmailVerification],
    settings: FromDishka[Settings],
) -> None:
    await request_verification.execute(
        UserId(current_user.id),
        client_ip=resolve_client_ip(request, settings.platform.trusted_proxy_hops),
    )


@router.post(
    "/verify-email/confirm",
    responses=REJECTS_CREDENTIALS,
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Confirm an email address",
)
async def confirm_email_verification(
    payload: TokenSubmission,
    confirm_verification: FromDishka[ConfirmEmailVerification],
) -> None:
    await confirm_verification.execute(payload.token)


@router.post(
    "/password/forgot",
    responses=THROTTLED,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Send a password reset link",
)
async def forgot_password(
    request: Request,
    payload: EmailSubmission,
    request_reset: FromDishka[RequestPasswordReset],
    settings: FromDishka[Settings],
) -> None:
    """Always 202. Reporting whether the address is registered would make this endpoint an
    enumeration oracle, which the blind login is careful not to be."""
    await request_reset.execute(
        payload.email,
        client_ip=resolve_client_ip(request, settings.platform.trusted_proxy_hops),
    )


@router.post(
    "/password/reset",
    responses=REJECTS_CREDENTIALS,
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Set a new password",
)
async def reset_password(
    response: Response,
    payload: PasswordResetRequest,
    reset: FromDishka[ResetPassword],
    settings: FromDishka[Settings],
) -> None:
    await reset.execute(payload.token, payload.new_password)
    # Every session just died, so the cookie in this browser is dead too.
    clear_refresh_cookie(response, settings.cookies)


@router.post(
    "/password/change",
    responses=REQUIRES_TOKEN,
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Change the password",
)
async def change_password(
    request: Request,
    response: Response,
    current_user: CurrentUser,
    payload: PasswordChangeRequest,
    change: FromDishka[ChangePassword],
    settings: FromDishka[Settings],
) -> None:
    await change.execute(
        UserId(current_user.id),
        payload.current_password,
        payload.new_password,
        presented_access_token(request),
    )
    clear_refresh_cookie(response, settings.cookies)


@router.post(
    "/reactivate/confirm",
    responses=REJECTS_CREDENTIALS,
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Restore a deactivated account",
)
async def confirm_reactivation(
    payload: TokenSubmission,
    confirm: FromDishka[ConfirmReactivation],
) -> None:
    """No session is issued: the link proves the mailbox, then the owner logs in."""
    await confirm.execute(payload.token)


@router.get("/sessions", responses=REQUIRES_TOKEN, summary="Live sessions on this account")
async def list_sessions(
    current_user: CurrentUser,
    sessions: FromDishka[ListSessions],
    tokens: FromDishka[TokenService],
    refresh_token: RefreshCookie = None,
) -> list[SessionResponse]:
    """The refresh cookie is scoped to this path, so it is here to be read - which is what
    lets the caller's own session be marked rather than guessed at."""
    current_jti = None
    if refresh_token:
        with suppress(InvalidRefreshTokenError):
            current_jti = tokens.decode_refresh(refresh_token).jti

    described = await sessions.execute(UserId(current_user.id), current_jti)
    return [
        SessionResponse(
            jti=session.jti,
            user_agent=session.user_agent,
            created_ip=session.created_ip,
            issued_at=session.issued_at,
            last_used_at=session.last_used_at,
            expires_at=session.expires_at,
            is_current=session.is_current,
        )
        for session in described
    ]


@router.delete(
    "/sessions/{jti}",
    responses=REQUIRES_TOKEN | MAY_BE_MISSING,
    status_code=status.HTTP_204_NO_CONTENT,
    summary="End one session",
)
async def revoke_session(
    jti: str,
    current_user: CurrentUser,
    revoke: FromDishka[RevokeSession],
) -> None:
    """Somebody else's session answers 404, exactly as a nonexistent one does."""
    await revoke.execute(UserId(current_user.id), TokenJti.parse(jti))


@router.get("/session", summary="Whether this caller has a session")
async def read_session(
    request: Request,
    get_session: FromDishka[GetSession],
    refresh_token: RefreshCookie = None,
) -> SessionStatusResponse:
    """A read-only probe, so a cold page load stops rotating a token just to ask.

    Cookie first, then the bearer token, so a client with no cookie jar has one endpoint
    for the same question.
    """
    user = await get_session.execute(refresh_token, presented_access_token(request))
    if user is None:
        return SessionStatusResponse(authenticated=False)
    return SessionStatusResponse(
        authenticated=True,
        user=UserResponse(
            id=user.id,
            email=user.email,
            username=user.username,
            email_verified_at=user.email_verified_at,
            created_at=user.created_at,
        ),
    )


@router.post(
    "/check-email", responses=THROTTLED, summary="Whether an address already has an account"
)
async def check_email(
    payload: EmailSubmission,
    request: Request,
    check: FromDishka[CheckEmail],
    settings: FromDishka[Settings],
) -> EmailCheckResponse:
    """Lets the sign-in funnel ask for a password or offer to create one, instead of
    guessing and correcting itself after the user has typed one."""
    exists = await check.execute(
        payload.email,
        client_ip=resolve_client_ip(request, settings.platform.trusted_proxy_hops),
    )
    return EmailCheckResponse(exists=exists)
