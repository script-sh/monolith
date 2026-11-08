from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter

from src.app.application.common.ports.step_generator import Turn
from src.app.application.playbooks.use_cases.generate_steps import (
    GenerateSteps,
    GetGenerationStatus,
)
from src.app.domain.workspaces.value_objects import WorkspaceId
from src.app.presentation.api.v1.dependencies.auth import CurrentPrincipal
from src.app.presentation.api.v1.dependencies.scope import WorkspaceFilter, workspace_scope
from src.app.presentation.api.v1.responses import (
    COMMON_ERRORS,
    FORBIDDEN,
    PAYMENT_REQUIRED,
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


@router.get(
    "/generation",
    responses=REQUIRES_TOKEN | FORBIDDEN,
    summary="Whether generation can be used",
)
async def generation_status(
    actor: CurrentPrincipal,
    status: FromDishka[GetGenerationStatus],
    workspace: WorkspaceFilter = None,
) -> GenerationStatusResponse:
    """`source` says whose model answers: `workspace` (its own provider), `platform` or `none`.
    `daily_limit` and `used` count the caller's last 24 hours, are a read and never a hit, and are
    null unless the platform answers. Without `workspace` it is the caller's personal one."""
    result = await status.execute(actor, workspace_scope(workspace))
    return GenerationStatusResponse(
        available=result.available,
        daily_limit=result.daily_limit,
        used=result.used,
        source=result.source,
        model=result.model,
    )


@router.post(
    "/playbooks/generate",
    responses=REQUIRES_TOKEN | FORBIDDEN | TOO_LARGE | THROTTLED | PAYMENT_REQUIRED,
    summary="Draft steps from a description",
)
async def generate_steps(
    actor: CurrentPrincipal,
    payload: GenerateRequest,
    generate: FromDishka[GenerateSteps],
) -> GenerateResponse:
    """Returns a draft and stores nothing; publish it through the usual create or mint. Every
    attempt runs the whole gate, and the best attempt comes back even with findings left
    (`ok: false`). 422 `generation_refused` or `generation_failed`; 503 `generation_disabled`,
    `generation_unavailable`, `gate_unavailable`, `ai_invalid_key` or `ai_providers_disabled`;
    402 `ai_insufficient_funds`; 429 once the daily allowance is spent (platform route only) or
    `ai_rate_limited`. `workspace_id` needs EDIT there; absent is the personal workspace."""
    result = await generate.execute(
        actor,
        None if payload.workspace_id is None else WorkspaceId(payload.workspace_id),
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
