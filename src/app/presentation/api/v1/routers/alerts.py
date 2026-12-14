"""Alert rules over machine metrics (`MACHINE_INSIGHT_PLAN` 3.3)."""

from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, Query, Response, status
from pydantic import BaseModel, Field

from src.app.application.fleet.alerts import ManageAlerts, RuleDraft
from src.app.domain.fleet.alerts import AlertMetric, AlertRule, AlertState, Severity
from src.app.domain.workspaces.value_objects import WorkspaceId
from src.app.presentation.api.v1.dependencies.auth import CurrentPrincipal
from src.app.presentation.api.v1.responses import (
    COMMON_ERRORS,
    CONFLICTS,
    FORBIDDEN,
    MAY_BE_MISSING,
)

router = APIRouter(tags=["alerts"], route_class=DishkaRoute, responses=COMMON_ERRORS)

_Label = Annotated[str, Field(max_length=130)]


class AlertRuleResponse(BaseModel):
    id: UUID
    workspace_id: UUID
    name: str
    metric: AlertMetric
    operator: str
    threshold: float
    for_minutes: int
    severity: Severity
    mount: str | None
    selector: dict[str, str]
    muted_until: datetime | None
    created_at: datetime | None


class AlertRuleRequest(BaseModel):
    name: Annotated[str, Field(min_length=1, max_length=100)]
    metric: AlertMetric
    operator: Annotated[str, Field(pattern=r"^[<>]$")] = ">"
    threshold: float = 0
    for_minutes: Annotated[int, Field(ge=0, le=1440)] = 0
    severity: Severity = Severity.WARNING
    mount: Annotated[str | None, Field(max_length=200)] = None
    selector: Annotated[list[_Label], Field(max_length=20)] = []


class AlertRulePatch(BaseModel):
    name: Annotated[str | None, Field(min_length=1, max_length=100)] = None
    operator: Annotated[str | None, Field(pattern=r"^[<>]$")] = None
    threshold: float | None = None
    for_minutes: Annotated[int | None, Field(ge=0, le=1440)] = None
    severity: Severity | None = None
    mount: Annotated[str | None, Field(max_length=200)] = None
    selector: Annotated[list[_Label] | None, Field(max_length=20)] = None


class MuteRequest(BaseModel):
    minutes: Annotated[int, Field(ge=0, le=43_200)]


class OpenAlertResponse(BaseModel):
    rule: AlertRuleResponse
    machine_id: UUID
    machine_name: str
    state: AlertState
    since: datetime
    value: float | None


class OpenAlertsResponse(BaseModel):
    items: list[OpenAlertResponse]


def _rule(rule: AlertRule) -> AlertRuleResponse:
    return AlertRuleResponse(
        id=rule.id,
        workspace_id=rule.workspace_id.value,
        name=rule.name,
        metric=rule.metric,
        operator=rule.operator,
        threshold=rule.threshold,
        for_minutes=rule.for_minutes,
        severity=rule.severity,
        mount=rule.mount,
        selector=rule.selector,
        muted_until=rule.muted_until,
        created_at=rule.created_at,
    )


@router.get(
    "/workspaces/{workspace_id}/alert-rules",
    responses=FORBIDDEN,
    summary="The workspace's alert rules",
)
async def list_alert_rules(
    workspace_id: UUID, actor: CurrentPrincipal, alerts: FromDishka[ManageAlerts]
) -> list[AlertRuleResponse]:
    return [_rule(rule) for rule in await alerts.rules(actor, WorkspaceId(workspace_id))]


@router.post(
    "/workspaces/{workspace_id}/alert-rules",
    status_code=status.HTTP_201_CREATED,
    responses={**FORBIDDEN, **CONFLICTS},
    summary="Add an alert rule (admin)",
)
async def create_alert_rule(
    workspace_id: UUID,
    payload: AlertRuleRequest,
    actor: CurrentPrincipal,
    alerts: FromDishka[ManageAlerts],
) -> AlertRuleResponse:
    """`silent` fires at once when a machine misses three heartbeats; every other metric needs
    `for_minutes` of 1-1440. `mount` narrows a disk or inode rule to one mount point."""
    created = await alerts.create(
        actor,
        WorkspaceId(workspace_id),
        RuleDraft(
            payload.name,
            payload.metric,
            payload.operator,
            payload.threshold,
            payload.for_minutes,
            payload.severity,
            payload.mount,
            tuple(payload.selector),
        ),
    )
    return _rule(created)


@router.patch(
    "/alert-rules/{rule_id}",
    responses={**FORBIDDEN, **MAY_BE_MISSING},
    summary="Change an alert rule (admin)",
)
async def update_alert_rule(
    rule_id: UUID,
    payload: AlertRulePatch,
    actor: CurrentPrincipal,
    alerts: FromDishka[ManageAlerts],
) -> AlertRuleResponse:
    changes: dict[str, Any] = payload.model_dump(exclude_unset=True)
    return _rule(await alerts.update(actor, rule_id, changes))


@router.delete(
    "/alert-rules/{rule_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={**FORBIDDEN, **MAY_BE_MISSING},
    summary="Remove an alert rule (admin)",
)
async def delete_alert_rule(
    rule_id: UUID, actor: CurrentPrincipal, alerts: FromDishka[ManageAlerts]
) -> Response:
    await alerts.delete(actor, rule_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/alert-rules/{rule_id}/mute",
    responses={**FORBIDDEN, **MAY_BE_MISSING},
    summary="Silence a rule's notifications for some minutes (0 unmutes)",
)
async def mute_alert_rule(
    rule_id: UUID,
    payload: MuteRequest,
    actor: CurrentPrincipal,
    alerts: FromDishka[ManageAlerts],
) -> AlertRuleResponse:
    """A muted rule keeps evaluating, so the bell still shows what is open; only the
    notifications stop."""
    return _rule(await alerts.mute(actor, rule_id, payload.minutes))


@router.get(
    "/workspaces/{workspace_id}/alerts",
    responses=FORBIDDEN,
    summary="Open alerts: what is firing or about to",
)
async def open_alerts(
    workspace_id: UUID,
    actor: CurrentPrincipal,
    alerts: FromDishka[ManageAlerts],
    state: Annotated[AlertState | None, Query()] = None,
) -> OpenAlertsResponse:
    found = await alerts.open_alerts(actor, WorkspaceId(workspace_id), state)
    return OpenAlertsResponse(
        items=[
            OpenAlertResponse(
                rule=_rule(item.rule),
                machine_id=item.machine_id,
                machine_name=item.machine_name,
                state=item.state,
                since=item.since,
                value=item.value,
            )
            for item in found
        ]
    )
