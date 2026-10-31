from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter

from src.app.application.common.ports.step_generator import Turn
from src.app.application.playbooks.use_cases.generate_steps import (
    GenerateSteps,
    GetGenerationStatus,
)
from src.app.domain.users.value_objects.user_id import UserId
from src.app.presentation.api.v1.dependencies.auth import CurrentUser
from src.app.presentation.api.v1.responses import (
    COMMON_ERRORS,
    REQUIRES_TOKEN,
    THROTTLED,
    TOO_LARGE,
)
from src.app.presentation.api.v1.routers.playbooks import to_commands
from src.app.presentation.api.v1.schemas.playbook_schemas import (
    FindingResponse,
    GeneratedStepResponse,
    GenerateRequest,
    GenerateResponse,
    GenerationStatusResponse,
)

router = APIRouter(tags=["generation"], route_class=DishkaRoute, responses=COMMON_ERRORS)


@router.get("/generation", responses=REQUIRES_TOKEN, summary="Whether generation can be used")
async def generation_status(
    current_user: CurrentUser, status: FromDishka[GetGenerationStatus]
) -> GenerationStatusResponse:
    """`used` counts the caller's last 24 hours and is a read, never a hit."""
    result = await status.execute(UserId(current_user.id))
    return GenerationStatusResponse(
        available=result.available, daily_limit=result.daily_limit, used=result.used
    )


@router.post(
    "/playbooks/generate",
    responses=REQUIRES_TOKEN | TOO_LARGE | THROTTLED,
    summary="Draft steps from a description",
)
async def generate_steps(
    current_user: CurrentUser,
    payload: GenerateRequest,
    generate: FromDishka[GenerateSteps],
) -> GenerateResponse:
    """Returns a draft and stores nothing; publish it through the usual create or mint. Every
    attempt runs the whole gate, and the best attempt comes back even with findings left
    (`ok: false`). 422 `generation_refused` or `generation_failed`; 503 `generation_disabled`,
    `generation_unavailable` or `gate_unavailable`; 429 once the daily allowance is spent."""
    result = await generate.execute(
        UserId(current_user.id),
        description=payload.description,
        targets=payload.targets_or_every(),
        steps=to_commands(payload.steps),
        history=[Turn(turn.role, turn.content) for turn in payload.history],
    )
    return GenerateResponse(
        ok=result.ok,
        title=result.title,
        steps=[
            GeneratedStepResponse(payload=step.model_dump(mode="json"), context=None)
            for step in result.steps
        ],
        notes=list(result.notes),
        findings=[
            FindingResponse(field=finding.field, code=finding.code, message=finding.message)
            for finding in result.findings
        ],
        required_variables=list(result.required_variables),
        attempts=result.attempts,
        remaining=result.remaining,
    )
