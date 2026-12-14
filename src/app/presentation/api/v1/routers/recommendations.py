"""Hygiene recommendations (`MACHINE_INSIGHT_PLAN` 6.3)."""

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, Query, Response, status
from pydantic import BaseModel, Field

from src.app.application.fleet.recommendations import (
    DismissRecommendation,
    MachineRecommendations,
    RecommendationDraft,
    RecommendationDrafts,
    RecommendationSummary,
)
from src.app.domain.fleet.hygiene import Rule
from src.app.domain.workspaces.value_objects import WorkspaceId
from src.app.presentation.api.v1.dependencies.auth import CurrentPrincipal
from src.app.presentation.api.v1.responses import (
    COMMON_ERRORS,
    FORBIDDEN,
    MAY_BE_MISSING,
    THROTTLED,
)
from src.app.presentation.api.v1.schemas.playbook_schemas import (
    FindingResponse,
    GeneratedStepResponse,
    GenerateResponse,
)

router = APIRouter(tags=["recommendations"], route_class=DishkaRoute, responses=COMMON_ERRORS)

Group = Literal["security", "updates", "cleanup", "maybe_unused", "exposure"]
Subject = Annotated[str, Field(min_length=1, max_length=200)]


class RecommendationResponse(BaseModel):
    rule: str
    subject: str
    group: str
    confidence: str
    evidence: dict[str, Any]
    step: dict[str, Any] | None
    saves_mb: int | None
    dismissed: bool
    computed_at: datetime


class RecommendationsResponse(BaseModel):
    items: list[RecommendationResponse]
    saves_mb: int


class DismissRequest(BaseModel):
    rule: Rule
    subject: Subject
    reason: Annotated[str | None, Field(max_length=500)] = None


class DraftItem(BaseModel):
    rule: Rule
    subject: Subject


class MachineDraftRequest(BaseModel):
    items: Annotated[list[DraftItem], Field(min_length=1, max_length=50)]


class WorkspaceDraftRequest(BaseModel):
    rule: Rule
    subjects: Annotated[list[Subject], Field(min_length=1, max_length=50)]
    selector: Annotated[str | None, Field(max_length=1000)] = None


class RuleTotalResponse(BaseModel):
    rule: str
    group: str
    machines: int
    findings: int
    saves_mb: int


class RecommendationSummaryResponse(BaseModel):
    rules: list[RuleTotalResponse]
    saves_mb: int


class RecommendationDraftResponse(GenerateResponse):
    """The `generate` draft plus the targets its steps were checked against, so a client can
    create the playbook with exactly those."""

    targets: list[str]


def _draft_response(draft: RecommendationDraft) -> RecommendationDraftResponse:
    return RecommendationDraftResponse(
        ok=draft.ok,
        title=draft.title,
        targets=draft.targets,
        steps=[
            GeneratedStepResponse(payload=step.payload.model_dump(mode="json"), context=None)
            for step in draft.steps
        ],
        notes=draft.notes,
        findings=[
            FindingResponse(field=item.field, code=item.code, message=item.message)
            for item in draft.findings
        ],
        required_variables=list(draft.required_variables),
        attempts=1,
        remaining=None,
    )


@router.get(
    "/machines/{machine_id}/recommendations",
    responses=FORBIDDEN | MAY_BE_MISSING,
    summary="What could be tidier on a machine",
)
async def machine_recommendations(
    machine_id: UUID,
    actor: CurrentPrincipal,
    recommendations: FromDishka[MachineRecommendations],
    group: Annotated[Group | None, Query()] = None,
    include_dismissed: Annotated[bool, Query()] = False,
) -> RecommendationsResponse:
    """Recomputed after every inventory. A dismissal holds while the evidence stays the same and
    lapses when it changes; `include_dismissed=1` shows them too."""
    found = await recommendations.list(
        actor, machine_id, group, include_dismissed=include_dismissed
    )
    return RecommendationsResponse(
        items=[
            RecommendationResponse(
                rule=item.rule,
                subject=item.subject,
                group=item.group,
                confidence=item.confidence,
                evidence=item.evidence,
                step=item.step,
                saves_mb=item.saves_mb,
                dismissed=item.dismissed,
                computed_at=item.computed_at,
            )
            for item in found
        ],
        saves_mb=sum(item.saves_mb or 0 for item in found if not item.dismissed),
    )


@router.post(
    "/machines/{machine_id}/recommendations/dismiss",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=FORBIDDEN | MAY_BE_MISSING,
    summary="Stop showing a recommendation until its evidence changes",
)
async def dismiss_recommendation(
    machine_id: UUID,
    payload: DismissRequest,
    actor: CurrentPrincipal,
    dismiss: FromDishka[DismissRecommendation],
) -> Response:
    await dismiss.execute(actor, machine_id, payload.rule.value, payload.subject, payload.reason)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/machines/{machine_id}/recommendations/draft",
    responses=FORBIDDEN | MAY_BE_MISSING | THROTTLED,
    summary="Draft steps for chosen recommendations",
)
async def draft_for_machine(
    machine_id: UUID,
    payload: MachineDraftRequest,
    actor: CurrentPrincipal,
    drafts: FromDishka[RecommendationDrafts],
) -> RecommendationDraftResponse:
    """The same draft shape as `POST /playbooks/generate`, stored nowhere: the editor opens it.
    Targets are the machine's OS family. Advice without a step is `422
    recommendation_without_step`."""
    draft = await drafts.for_machine(
        actor, machine_id, [(item.rule.value, item.subject) for item in payload.items]
    )
    return _draft_response(draft)


@router.get(
    "/workspaces/{workspace_id}/recommendations/summary",
    responses=FORBIDDEN,
    summary="Recommendations across the fleet",
)
async def recommendation_summary(
    workspace_id: UUID,
    actor: CurrentPrincipal,
    summary: FromDishka[RecommendationSummary],
) -> RecommendationSummaryResponse:
    totals = await summary.of(actor, WorkspaceId(workspace_id))
    return RecommendationSummaryResponse(
        rules=[
            RuleTotalResponse(
                rule=item.rule,
                group=item.group,
                machines=item.machines,
                findings=item.findings,
                saves_mb=item.saves_mb,
            )
            for item in totals
        ],
        saves_mb=sum(item.saves_mb for item in totals),
    )


@router.post(
    "/workspaces/{workspace_id}/recommendations/draft",
    responses=FORBIDDEN | MAY_BE_MISSING | THROTTLED,
    summary="One draft for the same finding on many machines",
)
async def draft_for_workspace(
    workspace_id: UUID,
    payload: WorkspaceDraftRequest,
    actor: CurrentPrincipal,
    drafts: FromDishka[RecommendationDrafts],
) -> RecommendationDraftResponse:
    """Collects the step of `rule` for each of `subjects` on the machines `selector` matches
    (all when absent, at most 200), once per distinct step."""
    draft = await drafts.for_workspace(
        actor, WorkspaceId(workspace_id), payload.rule.value, payload.subjects, payload.selector
    )
    return _draft_response(draft)
