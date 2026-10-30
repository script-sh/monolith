from uuid import UUID

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, BackgroundTasks, Request

from src.app.application.playbooks.use_cases.analyze_version import (
    AnalysisDTO,
    GetAnalysis,
    RetryAnalysis,
)
from src.app.application.playbooks.use_cases.compile_target import CompileTarget
from src.app.application.playbooks.use_cases.explain_version import ExplainVersion
from src.app.application.playbooks.use_cases.read_playbooks import GetVersion, GetVersionScript
from src.app.domain.compiler.targets import Target
from src.app.domain.playbooks.value_objects.identifiers import VersionId
from src.app.domain.users.value_objects.user_id import UserId
from src.app.presentation.api.v1.background import analyze_later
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
    AnalysisFindingResponse,
    AnalysisResponse,
    ExplanationResponse,
    FindingResponse,
    ScriptResponse,
    StepExplanationResponse,
    TargetResponse,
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


@router.get(
    "/{version_id}/targets/{target}",
    responses=REQUIRES_TOKEN | FORBIDDEN | MAY_BE_MISSING | CONFLICTS | THROTTLED,
    summary="This version as Bash, a Dockerfile or cloud-init",
)
async def compile_target(
    version_id: UUID,
    target: Target,
    current_user: CurrentUser,
    compile_to: FromDishka[CompileTarget],
) -> TargetResponse:
    """Owner-only, derived on demand and never stored (`COMPILE_TARGETS_SPEC.md`). `bash` is the
    stored script. `dockerfile` is rebuilt from the same step fragments and re-checked by the whole
    gate, so it is throttled like the dry run. `cloud-init` carries the stored script byte for byte
    and refuses a version that needs variables. A step a target cannot express makes it `ok: false`
    with findings naming the step. 409 `version_not_compiled` as for the script."""
    result = await compile_to.execute(UserId(current_user.id), VersionId(version_id), target)
    return TargetResponse(
        target=result.target.value,
        ok=result.ok,
        content=result.content,
        filename=result.filename,
        media_type=result.media_type,
        findings=[
            FindingResponse(field=finding.field, code=finding.code, message=finding.message)
            for finding in result.findings
        ],
    )


def _analysis(result: AnalysisDTO) -> AnalysisResponse:
    return AnalysisResponse(
        status=result.status,
        verdict=result.verdict,
        risk_score=result.risk_score,
        summary=result.summary,
        findings=[
            AnalysisFindingResponse(
                step_index=finding.step_index,
                severity=finding.severity.value,
                category=finding.category.value,
                message=finding.message,
            )
            for finding in result.findings
        ],
        analyzer=result.analyzer,
    )


@router.get(
    "/{version_id}/analysis",
    responses=REQUIRES_TOKEN | FORBIDDEN | MAY_BE_MISSING,
    summary="The advisory safety review of this version",
)
async def read_analysis(
    version_id: UUID,
    current_user: CurrentUser,
    analysis: FromDishka[GetAnalysis],
) -> AnalysisResponse:
    """Written after the version was published, by a model or the offline rules
    (`ANALYSIS_SPEC.md`). `pending` until then; advisory, never a gate."""
    return _analysis(await analysis.execute(UserId(current_user.id), VersionId(version_id)))


@router.post(
    "/{version_id}/analysis",
    responses=REQUIRES_TOKEN | FORBIDDEN | MAY_BE_MISSING | CONFLICTS,
    summary="Run the safety review again",
)
async def retry_analysis(
    request: Request,
    background: BackgroundTasks,
    version_id: UUID,
    current_user: CurrentUser,
    retry: FromDishka[RetryAnalysis],
) -> AnalysisResponse:
    """Only a `failed` or `skipped` review, or a version that has none; 409
    `analysis_not_retryable` otherwise. Answers `pending` and runs after the response."""
    result = await retry.execute(UserId(current_user.id), VersionId(version_id))
    if result.status == "pending":
        background.add_task(analyze_later, request.app, version_id)
    return _analysis(result)
