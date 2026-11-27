"""Workspace policy, workspace IP rules, the activity log, and a version's link limits and hold
(`POLICIES_SPEC.md`)."""

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, Query, status
from pydantic import BaseModel, Field

from src.app.application.playbooks.use_cases.approvals import (
    MAX_REASON_LENGTH,
    DecideApproval,
    GetApproval,
    ListPendingApprovals,
)
from src.app.application.playbooks.use_cases.link_policy import (
    GetHold,
    GetLimits,
    HoldDTO,
    LimitsDTO,
    ReleaseVersion,
    SetLimits,
    WithdrawRelease,
)
from src.app.application.workspaces.notifications import (
    ChannelDTO,
    CreateChannel,
    ListChannels,
    ListDeliveries,
    RemoveChannel,
    TestChannel,
)
from src.app.application.workspaces.policies import (
    AddWorkspaceIpRule,
    GetPolicy,
    ListActivity,
    ListWorkspaceIpRules,
    PolicyDTO,
    RemoveWorkspaceIpRule,
    UpdatePolicy,
    WorkspaceIpRuleDTO,
)
from src.app.domain.playbooks.value_objects.identifiers import VersionId
from src.app.domain.playbooks.value_objects.ip_rule import IpRuleMode
from src.app.domain.playbooks.value_objects.link_limits import MAX_PULLS_LIMIT
from src.app.domain.workspaces.activity import MAX_ACTIVITY_PAGE
from src.app.domain.workspaces.notifications import MAX_DELIVERIES_LISTED
from src.app.domain.workspaces.policy import MAX_DENY_RULES, MAX_DENY_VALUE
from src.app.domain.workspaces.value_objects import WorkspaceId
from src.app.presentation.api.v1.dependencies.auth import CurrentPrincipal
from src.app.presentation.api.v1.responses import (
    COMMON_ERRORS,
    CONFLICTS,
    FORBIDDEN,
    MAY_BE_MISSING,
    REQUIRES_TOKEN,
)

router = APIRouter(tags=["policies"], route_class=DishkaRoute, responses=COMMON_ERRORS)

SCOPED = REQUIRES_TOKEN | FORBIDDEN | MAY_BE_MISSING


class DenyRuleBody(BaseModel):
    # `module`, `package` or `command`.
    kind: str = Field(min_length=1, max_length=16)
    value: str = Field(min_length=1, max_length=MAX_DENY_VALUE)


class PolicyBody(BaseModel):
    denylist: list[DenyRuleBody] = Field(max_length=MAX_DENY_RULES)
    # `off`, `high` or `critical`.
    analysis_gate: str
    # Every new version waits for a second admin (FOUR_EYES_SPEC.md); needs two admins.
    four_eyes: bool = False


class WorkspaceIpRuleRequest(BaseModel):
    mode: IpRuleMode
    cidr: str = Field(min_length=1, max_length=64)


class WorkspaceIpRuleResponse(BaseModel):
    id: int
    mode: str
    cidr: str
    created_at: datetime


class WorkspaceIpRuleListResponse(BaseModel):
    items: list[WorkspaceIpRuleResponse]


class ActivityResponse(BaseModel):
    id: int
    action: str
    # The username, or null once the account is gone.
    actor: str | None
    details: dict[str, Any]
    created_at: datetime


class ActivityListResponse(BaseModel):
    items: list[ActivityResponse]
    total: int


class LimitsRequest(BaseModel):
    expires_at: datetime | None = None
    max_pulls: int | None = Field(default=None, ge=1, le=MAX_PULLS_LIMIT)


class LimitsResponse(BaseModel):
    expires_at: datetime | None
    max_pulls: int | None
    pulls_used: int


class HeldRuleResponse(BaseModel):
    step_index: int
    kind: str
    value: str


class HoldResponse(BaseModel):
    held: bool
    # `policy` or `analysis` while held.
    reason: str | None
    rules: list[HeldRuleResponse]
    verdict: str | None
    # True while the safety review gate holds it and an admin could release it.
    releasable: bool
    released_by: str | None
    released_at: datetime | None


def _policy(found: PolicyDTO) -> PolicyBody:
    return PolicyBody(
        denylist=[DenyRuleBody(kind=kind, value=value) for kind, value in found.denylist],
        analysis_gate=found.analysis_gate,
        four_eyes=found.four_eyes,
    )


def _rule(found: WorkspaceIpRuleDTO) -> WorkspaceIpRuleResponse:
    return WorkspaceIpRuleResponse(
        id=found.id, mode=found.mode, cidr=found.cidr, created_at=found.created_at
    )


def _limits(found: LimitsDTO) -> LimitsResponse:
    return LimitsResponse(
        expires_at=found.expires_at, max_pulls=found.max_pulls, pulls_used=found.pulls_used
    )


def _hold(found: HoldDTO) -> HoldResponse:
    return HoldResponse(
        held=found.held,
        reason=found.reason,
        rules=[
            HeldRuleResponse(step_index=index, kind=kind, value=value)
            for index, kind, value in found.rules
        ],
        verdict=found.verdict,
        releasable=found.releasable,
        released_by=found.released_by,
        released_at=found.released_at,
    )


@router.get("/workspaces/{workspace_id}/policy", responses=SCOPED, summary="The workspace policy")
async def read_policy(
    workspace_id: UUID, actor: CurrentPrincipal, policy: FromDishka[GetPolicy]
) -> PolicyBody:
    """Any member: knowing what will be refused is part of authoring."""
    return _policy(await policy.execute(actor, WorkspaceId(workspace_id)))


@router.put(
    "/workspaces/{workspace_id}/policy", responses=SCOPED, summary="Replace the workspace policy"
)
async def update_policy(
    workspace_id: UUID,
    actor: CurrentPrincipal,
    payload: PolicyBody,
    update: FromDishka[UpdatePolicy],
) -> PolicyBody:
    """Admin or owner. The denylist applies to every new version at publish and to every
    existing one on its next pull. `422 invalid_policy` for an unknown kind or gate;
    `409 four_eyes_quorum` to turn four-eyes on with fewer than two admins."""
    return _policy(
        await update.execute(
            actor,
            WorkspaceId(workspace_id),
            [(rule.kind, rule.value) for rule in payload.denylist],
            payload.analysis_gate,
            four_eyes=payload.four_eyes,
        )
    )


@router.get(
    "/workspaces/{workspace_id}/ip-rules", responses=SCOPED, summary="Workspace-wide IP rules"
)
async def list_workspace_ip_rules(
    workspace_id: UUID, actor: CurrentPrincipal, rules: FromDishka[ListWorkspaceIpRules]
) -> WorkspaceIpRuleListResponse:
    return WorkspaceIpRuleListResponse(
        items=[_rule(found) for found in await rules.execute(actor, WorkspaceId(workspace_id))]
    )


@router.post(
    "/workspaces/{workspace_id}/ip-rules",
    responses=SCOPED | CONFLICTS,
    status_code=status.HTTP_201_CREATED,
    summary="Add a workspace-wide IP rule",
)
async def add_workspace_ip_rule(
    workspace_id: UUID,
    actor: CurrentPrincipal,
    payload: WorkspaceIpRuleRequest,
    add: FromDishka[AddWorkspaceIpRule],
) -> WorkspaceIpRuleResponse:
    """Admin or owner. Evaluated with every playbook's own rules: any deny wins over every allow
    and every token; any allow opens a private playbook."""
    return _rule(
        await add.execute(actor, WorkspaceId(workspace_id), mode=payload.mode, cidr=payload.cidr)
    )


@router.delete(
    "/workspaces/{workspace_id}/ip-rules/{rule_id}",
    responses=SCOPED,
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Remove a workspace-wide IP rule",
)
async def remove_workspace_ip_rule(
    workspace_id: UUID,
    rule_id: int,
    actor: CurrentPrincipal,
    remove: FromDishka[RemoveWorkspaceIpRule],
) -> None:
    await remove.execute(actor, WorkspaceId(workspace_id), rule_id)


@router.get(
    "/workspaces/{workspace_id}/activity", responses=SCOPED, summary="Who changed what, and when"
)
async def list_activity(
    workspace_id: UUID,
    actor: CurrentPrincipal,
    activity: FromDishka[ListActivity],
    limit: Annotated[int, Query(ge=1, le=MAX_ACTIVITY_PAGE)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ActivityListResponse:
    """Admin or owner. Newest first, kept for a year."""
    entries, total = await activity.execute(
        actor, WorkspaceId(workspace_id), limit=limit, offset=offset
    )
    return ActivityListResponse(
        items=[
            ActivityResponse(
                id=entry.id,
                action=entry.action,
                actor=entry.actor,
                details=entry.details,
                created_at=entry.created_at,
            )
            for entry in entries
        ],
        total=total,
    )


@router.get("/versions/{version_id}/limits", responses=SCOPED, summary="A link's limits")
async def read_limits(
    version_id: UUID, actor: CurrentPrincipal, limits: FromDishka[GetLimits]
) -> LimitsResponse:
    return _limits(await limits.execute(actor, VersionId(version_id)))


@router.put("/versions/{version_id}/limits", responses=SCOPED, summary="Tighten a link's limits")
async def set_limits(
    version_id: UUID,
    actor: CurrentPrincipal,
    payload: LimitsRequest,
    limits: FromDishka[SetLimits],
) -> LimitsResponse:
    """Editor or above. An omitted field keeps its value; a given one may only be earlier or
    lower (`422 limits_loosened`). `max_pulls: 1` is a one-time link."""
    return _limits(
        await limits.execute(
            actor,
            VersionId(version_id),
            expires_at=payload.expires_at,
            max_pulls=payload.max_pulls,
        )
    )


@router.get(
    "/versions/{version_id}/hold", responses=SCOPED, summary="Whether the policy holds a version"
)
async def read_hold(
    version_id: UUID, actor: CurrentPrincipal, hold: FromDishka[GetHold]
) -> HoldResponse:
    """The answer `/pull` would give about the workspace policy, explained."""
    return _hold(await hold.execute(actor, VersionId(version_id)))


@router.post(
    "/versions/{version_id}/release",
    responses=SCOPED | CONFLICTS,
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Release a version held by the safety review gate",
)
async def release_version(
    version_id: UUID, actor: CurrentPrincipal, release: FromDishka[ReleaseVersion]
) -> None:
    """Admin or owner. `409 not_held` when the gate does not hold it."""
    await release.execute(actor, VersionId(version_id))


@router.delete(
    "/versions/{version_id}/release",
    responses=SCOPED,
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Withdraw a release",
)
async def withdraw_release(
    version_id: UUID, actor: CurrentPrincipal, withdraw: FromDishka[WithdrawRelease]
) -> None:
    await withdraw.execute(actor, VersionId(version_id))


class ApprovalResponse(BaseModel):
    # `pending`, `approved` or `rejected`; a version minted without four-eyes is `approved`.
    state: str
    requested_by: str | None
    requested_at: datetime | None
    decided_by: str | None
    decided_at: datetime | None
    reason: str | None
    # True when the caller may approve or reject it now.
    can_decide: bool
    # True once the version carries a signature: it may still be approved, never rejected
    # (`409 version_signed`).
    signed: bool


class DecisionRequest(BaseModel):
    # `approve` or `reject`.
    decision: Literal["approve", "reject"]
    reason: str | None = Field(default=None, max_length=MAX_REASON_LENGTH)


class PendingVersionResponse(BaseModel):
    version_id: UUID
    playbook_id: UUID
    playbook_title: str
    version_number: int
    requested_by: str | None
    requested_at: datetime


class PendingListResponse(BaseModel):
    items: list[PendingVersionResponse]


@router.get(
    "/versions/{version_id}/approval", responses=SCOPED, summary="A version's approval state"
)
async def read_approval(
    version_id: UUID, actor: CurrentPrincipal, approval: FromDishka[GetApproval]
) -> ApprovalResponse:
    found = await approval.execute(actor, VersionId(version_id))
    return ApprovalResponse(
        state=found.state,
        requested_by=found.requested_by,
        requested_at=found.requested_at,
        decided_by=found.decided_by,
        decided_at=found.decided_at,
        reason=found.reason,
        can_decide=found.can_decide,
        signed=found.signed,
    )


@router.post(
    "/versions/{version_id}/approval",
    responses=SCOPED | CONFLICTS,
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Approve or reject a waiting version",
)
async def decide_approval(
    version_id: UUID,
    actor: CurrentPrincipal,
    payload: DecisionRequest,
    decide: FromDishka[DecideApproval],
) -> None:
    """Admin or owner, and not the one who published it (`403 own_version`). Only a pending
    version can be decided (`409 not_pending`); a rejection is final. A version that already
    carries a signature can be approved but not rejected (`409 version_signed`)."""
    await decide.execute(
        actor,
        VersionId(version_id),
        approve=payload.decision == "approve",
        reason=payload.reason,
    )


@router.get(
    "/workspaces/{workspace_id}/approvals",
    responses=SCOPED,
    summary="Versions waiting for approval",
)
async def list_pending(
    workspace_id: UUID, actor: CurrentPrincipal, pending: FromDishka[ListPendingApprovals]
) -> PendingListResponse:
    """Admin or owner. Oldest first."""
    return PendingListResponse(
        items=[
            PendingVersionResponse(
                version_id=found.version_id.value,
                playbook_id=found.playbook_id.value,
                playbook_title=found.playbook_title,
                version_number=found.version_number,
                requested_by=found.requested_by,
                requested_at=found.requested_at,
            )
            for found in await pending.execute(actor, WorkspaceId(workspace_id))
        ]
    )


class ChannelRequest(BaseModel):
    # `webhook` or `email`.
    kind: str = Field(min_length=1, max_length=10)
    # An https:// URL for a webhook; a member's address for email.
    target: str = Field(min_length=1, max_length=500)
    events: list[str] = Field(min_length=1, max_length=10)


class ChannelResponse(BaseModel):
    id: int
    kind: str
    target: str
    events: list[str]
    created_by: str | None
    created_at: datetime


class CreatedChannelResponse(ChannelResponse):
    # A webhook's signing secret, returned only here.
    secret: str | None


class ChannelListResponse(BaseModel):
    items: list[ChannelResponse]


class DeliveryResponse(BaseModel):
    id: int
    channel_id: int
    kind: str
    target: str
    event: str
    # `pending`, `delivered` or `failed`.
    status: str
    attempts: int
    last_status: int | None
    last_error: str | None
    next_attempt_at: datetime | None
    delivered_at: datetime | None
    created_at: datetime


class DeliveryListResponse(BaseModel):
    items: list[DeliveryResponse]


def _channel(found: ChannelDTO) -> ChannelResponse:
    return ChannelResponse(
        id=found.id,
        kind=found.kind,
        target=found.target,
        events=found.events,
        created_by=found.created_by,
        created_at=found.created_at,
    )


@router.get(
    "/workspaces/{workspace_id}/channels", responses=SCOPED, summary="Notification channels"
)
async def list_channels(
    workspace_id: UUID, actor: CurrentPrincipal, channels: FromDishka[ListChannels]
) -> ChannelListResponse:
    """Admin or owner. Never the secret."""
    return ChannelListResponse(
        items=[
            _channel(found) for found in await channels.execute(actor, WorkspaceId(workspace_id))
        ]
    )


@router.post(
    "/workspaces/{workspace_id}/channels",
    responses=SCOPED | CONFLICTS,
    status_code=status.HTTP_201_CREATED,
    summary="Add a notification channel",
)
async def create_channel(
    workspace_id: UUID,
    actor: CurrentPrincipal,
    payload: ChannelRequest,
    create: FromDishka[CreateChannel],
) -> CreatedChannelResponse:
    """Admin or owner. A webhook answers its signing `secret` once. `422 invalid_channel` for an
    http URL, a private address or an address that is not a member's; `409 channel_limit`."""
    created = await create.execute(
        actor,
        WorkspaceId(workspace_id),
        kind=payload.kind,
        target=payload.target,
        events=payload.events,
    )
    return CreatedChannelResponse(**_channel(created.channel).model_dump(), secret=created.secret)


@router.delete(
    "/workspaces/{workspace_id}/channels/{channel_id}",
    responses=SCOPED,
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Remove a notification channel",
)
async def remove_channel(
    workspace_id: UUID,
    channel_id: int,
    actor: CurrentPrincipal,
    remove: FromDishka[RemoveChannel],
) -> None:
    await remove.execute(actor, WorkspaceId(workspace_id), channel_id)


@router.post(
    "/workspaces/{workspace_id}/channels/{channel_id}/test",
    responses=SCOPED,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Queue a test notification",
)
async def test_channel(
    workspace_id: UUID,
    channel_id: int,
    actor: CurrentPrincipal,
    test: FromDishka[TestChannel],
) -> None:
    """Delivered by the next run of the delivery job, like any other."""
    await test.execute(actor, WorkspaceId(workspace_id), channel_id)


@router.get("/workspaces/{workspace_id}/deliveries", responses=SCOPED, summary="The delivery log")
async def list_deliveries(
    workspace_id: UUID,
    actor: CurrentPrincipal,
    deliveries: FromDishka[ListDeliveries],
    limit: Annotated[int, Query(ge=1, le=MAX_DELIVERIES_LISTED)] = 50,
) -> DeliveryListResponse:
    """Admin or owner. Newest first, kept 30 days."""
    return DeliveryListResponse(
        items=[
            DeliveryResponse(
                id=found.id,
                channel_id=found.channel_id,
                kind=found.kind.value,
                target=found.target,
                event=found.event,
                status=found.status.value,
                attempts=found.attempts,
                last_status=found.last_status,
                last_error=found.last_error,
                next_attempt_at=found.next_attempt_at,
                delivered_at=found.delivered_at,
                created_at=found.created_at,
            )
            for found in await deliveries.execute(actor, WorkspaceId(workspace_id), limit)
        ]
    )
