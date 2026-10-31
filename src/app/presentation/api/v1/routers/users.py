from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, Request, Response, status

from src.app.application.users.use_cases.account_lifecycle import DeactivateAccount
from src.app.application.users.use_cases.claim_username import ClaimUsername
from src.app.application.users.use_cases.get_public_profile import GetPublicProfile
from src.app.application.users.use_cases.oauth import ListIdentities, UnlinkIdentity
from src.app.core.config.settings import Settings
from src.app.domain.users.value_objects.user_id import UserId
from src.app.presentation.api.v1.cookies import clear_refresh_cookie
from src.app.presentation.api.v1.dependencies.auth import CurrentUser, presented_access_token
from src.app.presentation.api.v1.responses import (
    COMMON_ERRORS,
    CONFLICTS,
    MAY_BE_MISSING,
    REQUIRES_TOKEN,
)
from src.app.presentation.api.v1.schemas.user_schemas import (
    DeactivateRequest,
    IdentityListResponse,
    IdentityResponse,
    PublicProfileResponse,
    UsernameClaimRequest,
    UserResponse,
)

router = APIRouter(
    prefix="/users", tags=["users"], route_class=DishkaRoute, responses=COMMON_ERRORS
)


@router.get("/me", responses=REQUIRES_TOKEN, summary="The authenticated user")
async def read_current_user(current_user: CurrentUser) -> UserResponse:
    return UserResponse.of(current_user)


@router.post(
    "/me/deactivate",
    responses=REQUIRES_TOKEN,
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Deactivate the account",
)
async def deactivate_account(
    request: Request,
    response: Response,
    current_user: CurrentUser,
    payload: DeactivateRequest,
    deactivate: FromDishka[DeactivateAccount],
    settings: FromDishka[Settings],
) -> None:
    """Reversible for a grace period, then a job deletes the row. Every session ends now."""
    await deactivate.execute(
        UserId(current_user.id), payload.password, presented_access_token(request)
    )
    clear_refresh_cookie(response, settings.cookies)


@router.post(
    "/me/username",
    responses=REQUIRES_TOKEN | CONFLICTS,
    summary="Choose a username, once",
)
async def claim_username(
    current_user: CurrentUser,
    payload: UsernameClaimRequest,
    claim: FromDishka[ClaimUsername],
) -> UserResponse:
    """`AUTH_HARDENING.md` D21: only while the handle is the generated one (`username_claimed`
    false); afterwards `409 username_already_claimed`."""
    return UserResponse.of(await claim.execute(UserId(current_user.id), payload.username))


@router.get(
    "/me/identities", responses=REQUIRES_TOKEN, summary="Provider accounts connected to this one"
)
async def list_identities(
    current_user: CurrentUser, identities: FromDishka[ListIdentities]
) -> IdentityListResponse:
    found = await identities.execute(UserId(current_user.id))
    return IdentityListResponse(items=[IdentityResponse.of(identity) for identity in found])


@router.delete(
    "/me/identities/{provider}",
    responses=REQUIRES_TOKEN | MAY_BE_MISSING,
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Disconnect a provider account",
)
async def unlink_identity(
    provider: str, current_user: CurrentUser, unlink: FromDishka[UnlinkIdentity]
) -> None:
    """`OAUTH_SPEC.md` O11: allowed for the last one too; an emailed code still signs in."""
    await unlink.execute(UserId(current_user.id), provider)


# Declared after /me so the literal routes win; a handle could never be "me" anyway,
# since it is reserved.
@router.get("/{username}", responses=MAY_BE_MISSING, summary="A user's public profile")
async def read_public_profile(
    username: str, get_profile: FromDishka[GetPublicProfile]
) -> PublicProfileResponse:
    """The shareable page behind /u/<username>, which the frontend routes to this."""
    profile = await get_profile.execute(username)
    return PublicProfileResponse(username=profile.username, joined_at=profile.joined_at)
