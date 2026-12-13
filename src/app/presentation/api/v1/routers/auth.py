from contextlib import suppress
from typing import Annotated, Final

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, Cookie, Request, Response, status
from fastapi.responses import JSONResponse

from src.app.application.common.ports.oauth_flows import OAuthIntent
from src.app.application.common.ports.token_service import TokenService
from src.app.application.users.dto.session_dto import MfaChallengeDTO, SessionDTO
from src.app.application.users.use_cases.account_lifecycle import ConfirmReactivation
from src.app.application.users.use_cases.authenticate_user import AuthenticateUser
from src.app.application.users.use_cases.change_password import ChangePassword
from src.app.application.users.use_cases.check_email import CheckEmail
from src.app.application.users.use_cases.get_session import GetSession
from src.app.application.users.use_cases.handoff import ExchangeHandoff, IssueHandoff
from src.app.application.users.use_cases.login_with_code import LoginWithCode, RequestLoginCode
from src.app.application.users.use_cases.logout import Logout
from src.app.application.users.use_cases.logout_everywhere import LogoutEverywhere
from src.app.application.users.use_cases.manage_sessions import ListSessions, RevokeSession
from src.app.application.users.use_cases.mfa import VerifyMfaSignIn
from src.app.application.users.use_cases.oauth import (
    FLOW_TTL_SECONDS,
    LinkProvider,
    OAuthGate,
    SignInWithProvider,
    StartProviderLink,
)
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
from src.app.core.errors.base import AppError
from src.app.domain.users.errors.user_errors import InvalidRefreshTokenError
from src.app.domain.users.value_objects.token_jti import TokenJti
from src.app.domain.users.value_objects.user_id import UserId
from src.app.domain.workspaces.organizations import OrganizationId
from src.app.presentation.api.client_ip import resolve_client_ip
from src.app.presentation.api.errors.handlers import app_error_response
from src.app.presentation.api.v1.cookies import (
    HANDOFF_BINDING_COOKIE,
    OAUTH_STATE_COOKIE,
    clear_handoff_binding_cookie,
    clear_oauth_state_cookie,
    clear_refresh_cookie,
    set_handoff_binding_cookie,
    set_oauth_state_cookie,
    set_refresh_cookie,
)
from src.app.presentation.api.v1.dependencies.auth import CurrentUser, presented_access_token
from src.app.presentation.api.v1.responses import (
    COMMON_ERRORS,
    CONFLICTS,
    MAY_BE_MISSING,
    REJECTS_CREDENTIALS,
    REQUIRES_REAUTH,
    REQUIRES_TOKEN,
    THROTTLED,
    Responses,
)
from src.app.presentation.api.v1.schemas.auth_schemas import (
    AccessTokenResponse,
    EmailCheckResponse,
    EmailSubmission,
    HandoffExchangeRequest,
    HandoffRequest,
    HandoffResponse,
    HandoffSessionResponse,
    LoginCodeSubmission,
    MfaChallengeResponse,
    MfaVerifyRequest,
    OAuthFinishRequest,
    OAuthProvidersResponse,
    OAuthStartResponse,
    PasswordChangeRequest,
    PasswordResetRequest,
    ReauthenticationRequest,
    RefreshRequest,
    SessionResponse,
    SessionStatusResponse,
    TokenSubmission,
)
from src.app.presentation.api.v1.schemas.user_schemas import (
    IdentityResponse,
    LoginRequest,
    RegisterRequest,
    UserResponse,
)

router = APIRouter(prefix="/auth", tags=["auth"], route_class=DishkaRoute, responses=COMMON_ERRORS)

RefreshCookie = Annotated[str | None, Cookie(alias="refresh_token")]
OAuthStateCookie = Annotated[str | None, Cookie(alias=OAUTH_STATE_COOKIE)]
HandoffBindingCookie = Annotated[str | None, Cookie(alias=HANDOFF_BINDING_COOKIE)]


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


HANDOFF_FAILURES: Final[Responses] = {
    404: {"description": "`organization_not_found`: the caller is not in that organisation."},
    503: {
        "description": "`console_unavailable`: no Console is configured. "
        "`handoff_unavailable`: Redis is down."
    },
}
HANDOFF_EXCHANGE_FAILURES: Final[Responses] = {
    401: {"description": "`invalid_handoff_code`: every way the code cannot be redeemed."},
    409: {"description": "`handoff_account_mismatch`: this browser holds another account."},
    503: {"description": "`handoff_unavailable`: Redis is down."},
}


@router.post(
    "/handoff",
    responses=REQUIRES_TOKEN | THROTTLED | HANDOFF_FAILURES,
    summary="Mint a one-time code that opens Console in this browser",
)
async def start_handoff(
    payload: HandoffRequest,
    response: Response,
    current_user: CurrentUser,
    issue: FromDishka[IssueHandoff],
    settings: FromDishka[Settings],
    refresh_token: RefreshCookie = None,
) -> HandoffResponse:
    """`AUTH_HARDENING.md` D27: needs the access token **and** this browser's live refresh
    cookie of the same user. The code works once, for 60 seconds, and only with the
    `handoff_binding` cookie set here, which script cannot read."""
    issued = await issue.execute(
        UserId(current_user.id),
        refresh_token,
        OrganizationId(payload.organization_id) if payload.organization_id else None,
    )
    set_handoff_binding_cookie(response, settings.cookies, issued.binding)
    return HandoffResponse(code=issued.code, expires_in=issued.expires_in, url=issued.url)


@router.post(
    "/handoff/exchange",
    response_model=HandoffSessionResponse,
    responses=THROTTLED | HANDOFF_EXCHANGE_FAILURES,
    summary="Redeem a handoff code for a session",
)
async def exchange_handoff(
    payload: HandoffExchangeRequest,
    request: Request,
    exchange: FromDishka[ExchangeHandoff],
    settings: FromDishka[Settings],
    binding: HandoffBindingCookie = None,
    refresh_token: RefreshCookie = None,
) -> Response:
    """Anonymous. The `handoff_binding` cookie is cleared whatever the outcome; without it the
    code is refused and left alone. This browser's refresh cookie, if it is the code's source,
    is rotated; another account's is a `409`."""
    try:
        redeemed = await exchange.execute(
            payload.code,
            binding,
            refresh_token,
            client_ip=resolve_client_ip(request, settings.platform.trusted_proxy_hops),
            user_agent=request.headers.get("user-agent"),
        )
    except AppError as error:
        failure = app_error_response(error)
        clear_handoff_binding_cookie(failure, settings.cookies)
        return failure
    session = redeemed.session
    body = HandoffSessionResponse(
        access_token=session.access_token,
        expires_in=session.expires_in,
        organization_id=redeemed.organization_id.value if redeemed.organization_id else None,
    )
    success = JSONResponse(body.model_dump(mode="json"))
    clear_handoff_binding_cookie(success, settings.cookies)
    set_refresh_cookie(
        success,
        settings.cookies,
        session.refresh_token,
        settings.security.refresh_token_ttl_seconds,
    )
    return success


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
        user=UserResponse.of(user),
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


OAUTH_FAILURES: Final[Responses] = {
    401: {"description": "`oauth_state_invalid` or `oauth_code_invalid`: start again."},
    404: {"description": "`oauth_provider_not_found`: this provider is not set up here."},
    503: {"description": "`oauth_unavailable`: the provider cannot be reached."},
}


@router.get("/oauth/providers", summary="Providers this deployment can sign in with")
async def oauth_providers(gate: FromDishka[OAuthGate]) -> OAuthProvidersResponse:
    return OAuthProvidersResponse(providers=[provider.value for provider in gate.enabled()])


@router.post(
    "/oauth/{provider}/start",
    responses=OAUTH_FAILURES | THROTTLED,
    summary="Begin signing in with a provider",
)
async def start_oauth(
    provider: str,
    request: Request,
    response: Response,
    gate: FromDishka[OAuthGate],
    settings: FromDishka[Settings],
) -> OAuthStartResponse:
    """`OAUTH_SPEC.md` O3, O4: send the browser to `authorize_url`; the provider brings it back
    to `/oauth/{provider}` on the frontend, which posts the code to `callback`."""
    started = await gate.start(
        provider,
        OAuthIntent.SIGN_IN,
        user_id=None,
        client_ip=resolve_client_ip(request, settings.platform.trusted_proxy_hops),
    )
    set_oauth_state_cookie(response, settings.cookies, started.state, FLOW_TTL_SECONDS)
    return OAuthStartResponse(authorize_url=started.authorize_url)


@router.post(
    "/oauth/{provider}/callback",
    responses=OAUTH_FAILURES | THROTTLED | MFA_CHALLENGE | CONFLICTS,
    summary="Finish signing in with a provider",
)
async def finish_oauth(
    provider: str,
    payload: OAuthFinishRequest,
    request: Request,
    response: Response,
    sign_in: FromDishka[SignInWithProvider],
    settings: FromDishka[Settings],
    browser_state: OAuthStateCookie = None,
) -> AccessTokenResponse | MfaChallengeResponse:
    """O6-O8: the account holding the identity, else the verified account with the address,
    else a new one. `409 oauth_account_exists` when the address belongs to an account that
    never verified it; `422 oauth_email_unverified`; `403 oauth_account_deactivated`."""
    result = await sign_in.execute(
        provider,
        code=payload.code,
        state=payload.state,
        browser_state=browser_state,
        client_ip=resolve_client_ip(request, settings.platform.trusted_proxy_hops),
        user_agent=request.headers.get("user-agent"),
    )
    clear_oauth_state_cookie(response, settings.cookies)
    return _session_or_challenge(response, settings, result)


@router.post(
    "/oauth/{provider}/link/start",
    responses=REQUIRES_REAUTH | OAUTH_FAILURES | THROTTLED,
    summary="Begin connecting a provider to this account",
)
async def start_oauth_link(
    provider: str,
    request: Request,
    response: Response,
    current_user: CurrentUser,
    start: FromDishka[StartProviderLink],
    settings: FromDishka[Settings],
    payload: ReauthenticationRequest | None = None,
) -> OAuthStartResponse:
    """D22, O13: needs `password` (or `code` for an account without one) and a verified
    address - `403 reauthentication_required`, `403 email_unverified`, `401 invalid_credentials`
    for a wrong proof."""
    proof = payload or ReauthenticationRequest()
    started = await start.execute(
        UserId(current_user.id),
        provider,
        password=proof.password,
        code=proof.code,
        client_ip=resolve_client_ip(request, settings.platform.trusted_proxy_hops),
    )
    set_oauth_state_cookie(response, settings.cookies, started.state, FLOW_TTL_SECONDS)
    return OAuthStartResponse(authorize_url=started.authorize_url)


@router.post(
    "/oauth/{provider}/link",
    responses=REQUIRES_REAUTH | OAUTH_FAILURES | THROTTLED | CONFLICTS,
    status_code=status.HTTP_201_CREATED,
    summary="Finish connecting a provider to this account",
)
async def finish_oauth_link(
    provider: str,
    payload: OAuthFinishRequest,
    request: Request,
    response: Response,
    current_user: CurrentUser,
    link: FromDishka[LinkProvider],
    settings: FromDishka[Settings],
    browser_state: OAuthStateCookie = None,
) -> IdentityResponse:
    """O10: `409 oauth_identity_taken` when another account holds it, `409
    oauth_provider_linked` when this one already has an account at the provider; `403
    email_unverified` for an account whose address was never verified (O13)."""
    identity = await link.execute(
        UserId(current_user.id),
        provider,
        code=payload.code,
        state=payload.state,
        browser_state=browser_state,
        client_ip=resolve_client_ip(request, settings.platform.trusted_proxy_hops),
    )
    clear_oauth_state_cookie(response, settings.cookies)
    return IdentityResponse.of(identity)
