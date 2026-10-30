from uuid import UUID

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter

from src.app.application.playbooks.use_cases.explain_version import ExplainVersion
from src.app.application.playbooks.use_cases.read_playbooks import GetVersion, GetVersionScript
from src.app.domain.playbooks.value_objects.identifiers import VersionId
from src.app.domain.users.value_objects.user_id import UserId
from src.app.presentation.api.v1.dependencies.auth import CurrentUser
from src.app.presentation.api.v1.responses import (
    COMMON_ERRORS,
    CONFLICTS,
    FORBIDDEN,
    MAY_BE_MISSING,
    REQUIRES_TOKEN,
    THROTTLED,
)
from src.app.presentation.api.v1.routers.playbooks import version_response
from src.app.presentation.api.v1.schemas.playbook_schemas import (
    ExplanationResponse,
    ScriptResponse,
    StepExplanationResponse,
    VersionResponse,
)

router = APIRouter(
    prefix="/versions", tags=["playbooks"], route_class=DishkaRoute, responses=COMMON_ERRORS
)


@router.get(
    "/{version_id}",
    responses=REQUIRES_TOKEN | FORBIDDEN | MAY_BE_MISSING,
    summary="One version, addressed by its own id",
)
async def read_version(
    version_id: UUID,
    current_user: CurrentUser,
    version: FromDishka[GetVersion],
) -> VersionResponse:
    """Flat rather than nested under the playbook, so there is no "what if the pair does not
    match" branch to get wrong - and symmetric with how the pull URL will address it.

    It shares an id with that future endpoint and nothing else: this one is owner-only, that
    one will be an unauthenticated capability link. They must not be unified later.
    """
    return version_response(await version.execute(UserId(current_user.id), VersionId(version_id)))


@router.get(
    "/{version_id}/script",
    responses=REQUIRES_TOKEN | FORBIDDEN | MAY_BE_MISSING | CONFLICTS,
    summary="The compiled script /pull serves for this version",
)
async def read_version_script(
    version_id: UUID,
    current_user: CurrentUser,
    script: FromDishka[GetVersionScript],
) -> ScriptResponse:
    """Owner-only, and JSON - this is for reading the script, not for running it, so it is not
    a second pull endpoint. 409 `version_not_compiled` for a version minted before the gate,
    which has no script to show. A revoked version's script stays readable."""
    found = await script.execute(UserId(current_user.id), VersionId(version_id))
    return ScriptResponse(
        script=found.script,
        content_hash=found.content_hash,
        byte_size=found.byte_size,
        compiler_version=found.compiler_version,
        gate_version=found.gate_version,
        created_at=found.created_at,
    )


@router.post(
    "/{version_id}/explain",
    responses=REQUIRES_TOKEN | FORBIDDEN | MAY_BE_MISSING | THROTTLED,
    summary="What this version will do, in words",
)
async def explain_version(
    version_id: UUID,
    current_user: CurrentUser,
    explain: FromDishka[ExplainVersion],
) -> ExplanationResponse:
    """Owner-only and advisory; nothing is stored in the database. Cached per version for 30 days,
    so a repeat costs nothing. Shares the daily allowance with generation: 429 when it is spent,
    503 `generation_disabled` / `generation_unavailable`, 422 `explanation_refused`."""
    result = await explain.execute(UserId(current_user.id), VersionId(version_id))
    return ExplanationResponse(
        summary=result.summary,
        steps=[StepExplanationResponse(index=s.index, text=s.text) for s in result.steps],
        cautions=list(result.cautions),
        cached=result.cached,
        remaining=result.remaining,
    )
