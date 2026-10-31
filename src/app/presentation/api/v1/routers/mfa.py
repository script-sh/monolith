"""Turning two-factor sign-in on and off (`MFA_SPEC.md`). The second step of a sign-in is
`/auth/mfa/verify` in the auth router, beside the other ways a session starts."""

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, status

from src.app.application.users.use_cases.mfa import ManageMfa
from src.app.domain.users.value_objects.user_id import UserId
from src.app.presentation.api.v1.dependencies.auth import CurrentUser
from src.app.presentation.api.v1.responses import COMMON_ERRORS, REQUIRES_TOKEN
from src.app.presentation.api.v1.schemas.auth_schemas import (
    MfaCodeRequest,
    MfaSetupResponse,
    MfaStatusResponse,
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


@router.post("/setup", summary="Start setting up an authenticator app")
async def setup_mfa(current_user: CurrentUser, manage: FromDishka[ManageMfa]) -> MfaSetupResponse:
    """`409 mfa_enabled` once on; `503 mfa_unavailable` when the server has no key. Nothing is
    enforced until `/enable` confirms a code."""
    started = await manage.setup(UserId(current_user.id))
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
    payload: MfaCodeRequest, current_user: CurrentUser, manage: FromDishka[ManageMfa]
) -> None:
    await manage.disable(UserId(current_user.id), payload.code)


@router.post("/recovery-codes", summary="Replace the recovery codes")
async def replace_recovery_codes(
    payload: MfaCodeRequest, current_user: CurrentUser, manage: FromDishka[ManageMfa]
) -> RecoveryCodesResponse:
    """The old set stops working at once."""
    codes = await manage.replace_recovery_codes(UserId(current_user.id), payload.code)
    return RecoveryCodesResponse(recovery_codes=codes)
