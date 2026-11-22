"""Turning two-factor sign-in on and off (`MFA_SPEC.md`). The second step of a sign-in is
`/auth/mfa/verify` in the auth router, beside the other ways a session starts."""

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, Request, status

from src.app.application.users.use_cases.mfa import ManageMfa
from src.app.core.config.settings import Settings
from src.app.domain.users.value_objects.user_id import UserId
from src.app.presentation.api.client_ip import resolve_client_ip
from src.app.presentation.api.v1.dependencies.auth import CurrentUser
from src.app.presentation.api.v1.responses import (
    COMMON_ERRORS,
    REQUIRES_REAUTH,
    REQUIRES_TOKEN,
    THROTTLED,
)
from src.app.presentation.api.v1.schemas.auth_schemas import (
    MfaCodeRequest,
    MfaSetupResponse,
    MfaStatusResponse,
    ReauthenticationRequest,
    RecoveryCodesResponse,
)

router = APIRouter(
    prefix="/auth/mfa",
    tags=["auth"],
    route_class=DishkaRoute,
    responses=COMMON_ERRORS | REQUIRES_TOKEN,
)


@router.get("", summary="Whether two-factor sign-in is on")
async def mfa_status(current_user: CurrentUser, manage: FromDishka[ManageMfa]) -> MfaStatusResponse:
    found = await manage.status(UserId(current_user.id))
    return MfaStatusResponse(
        enabled=found.enabled,
        enabled_at=found.enabled_at,
        recovery_codes_left=found.recovery_codes_left,
    )


@router.post(
    "/setup", responses=REQUIRES_REAUTH | THROTTLED, summary="Start setting up an authenticator app"
)
async def setup_mfa(
    request: Request,
    current_user: CurrentUser,
    manage: FromDishka[ManageMfa],
    settings: FromDishka[Settings],
    payload: ReauthenticationRequest | None = None,
) -> MfaSetupResponse:
    """`409 mfa_enabled` once on; `503 mfa_unavailable` when the server has no key. Nothing is
    enforced until `/enable` confirms a code. D22: needs `password` (or `code` for an account
    without one): `403 reauthentication_required`, `401 invalid_credentials` for a wrong proof."""
    proof = payload or ReauthenticationRequest()
    started = await manage.setup(
        UserId(current_user.id),
        password=proof.password,
        code=proof.code,
        client_ip=resolve_client_ip(request, settings.platform.trusted_proxy_hops),
    )
    return MfaSetupResponse(secret=started.secret, otpauth_uri=started.otpauth_uri)


@router.post("/enable", summary="Confirm a code from the app and turn two-factor sign-in on")
async def enable_mfa(
    payload: MfaCodeRequest, current_user: CurrentUser, manage: FromDishka[ManageMfa]
) -> RecoveryCodesResponse:
    """Returns ten recovery codes, the only time they are shown. `422 invalid_mfa_code`."""
    codes = await manage.enable(UserId(current_user.id), payload.code)
    return RecoveryCodesResponse(recovery_codes=codes)


@router.post(
    "/disable",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Turn two-factor sign-in off with a code from the app or a recovery code",
)
async def disable_mfa(
    request: Request,
    payload: MfaCodeRequest,
    current_user: CurrentUser,
    manage: FromDishka[ManageMfa],
    settings: FromDishka[Settings],
) -> None:
    """A wrong code counts against the account like a wrong password; `429` when blocked."""
    await manage.disable(
        UserId(current_user.id),
        payload.code,
        client_ip=resolve_client_ip(request, settings.platform.trusted_proxy_hops),
    )


@router.post("/recovery-codes", summary="Replace the recovery codes")
async def replace_recovery_codes(
    request: Request,
    payload: MfaCodeRequest,
    current_user: CurrentUser,
    manage: FromDishka[ManageMfa],
    settings: FromDishka[Settings],
) -> RecoveryCodesResponse:
    """The old set stops working at once. A wrong code counts against the account; `429`."""
    codes = await manage.replace_recovery_codes(
        UserId(current_user.id),
        payload.code,
        client_ip=resolve_client_ip(request, settings.platform.trusted_proxy_hops),
    )
    return RecoveryCodesResponse(recovery_codes=codes)
