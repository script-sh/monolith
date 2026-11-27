"""Machine tokens of a workspace and the machines that pull a playbook (`MACHINES_SPEC.md`)."""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, Query, status
from pydantic import BaseModel, Field

from src.app.application.playbooks.use_cases.machines import (
    ListMachines,
    ListVulnerabilities,
    MachineTimeline,
)
from src.app.application.playbooks.use_cases.playbook_stats import MAX_DAYS, GetPlaybookStats
from src.app.application.workspaces.machine_tokens import (
    CreateMachineToken,
    CreateOnboardingToken,
    ListMachineTokens,
    MachineTokenDTO,
    RevokeMachineToken,
)
from src.app.domain.playbooks.repositories.machine_activity_repository import (
    LastPull,
    LastRun,
    Machine,
    TimelineEntry,
)
from src.app.domain.playbooks.value_objects.identifiers import PlaybookId
from src.app.domain.workspaces.machine_tokens import (
    MAX_EXPIRY_DAYS,
    MAX_MACHINE_TOKEN_NAME,
    TokenPurpose,
)
from src.app.domain.workspaces.value_objects import WorkspaceId
from src.app.presentation.api.v1.dependencies.auth import CurrentPrincipal
from src.app.presentation.api.v1.responses import (
    COMMON_ERRORS,
    CONFLICTS,
    FORBIDDEN,
    MAY_BE_MISSING,
    REQUIRES_TOKEN,
)

router = APIRouter(tags=["machines"], route_class=DishkaRoute, responses=COMMON_ERRORS)

SCOPED = REQUIRES_TOKEN | FORBIDDEN | MAY_BE_MISSING


class MachineTokenRequest(BaseModel):
    name: str = Field(min_length=1, max_length=MAX_MACHINE_TOKEN_NAME)
    # Left out or null: every playbook of the workspace, now and later.
    playbook_ids: list[UUID] | None = Field(default=None, max_length=100)
    expires_in_days: int | None = Field(default=None, ge=1, le=MAX_EXPIRY_DAYS)
    # True lets a machine enrolling with this token keep the labels it sends; false (the
    # default) drops them, and an admin labels the machine.
    agent_labels: bool = False


class ScopedPlaybookResponse(BaseModel):
    id: UUID
    title: str


class MachineTokenResponse(BaseModel):
    id: int
    name: str
    prefix: str
    all_playbooks: bool
    playbooks: list[ScopedPlaybookResponse]
    created_by: str | None
    created_at: datetime
    expires_at: datetime | None
    last_used_at: datetime | None
    revoked_at: datetime | None
    # The enrolment window: null is no limit. Past `enroll_until`, or at zero enrolments left,
    # the token enrols nothing more, while the machines it enrolled keep working.
    enroll_until: datetime | None
    enrollments_left: int | None
    purpose: TokenPurpose
    # Whether a machine enrolling with it keeps the labels it sends.
    agent_labels: bool


class CreatedMachineTokenResponse(MachineTokenResponse):
    # The only time the secret appears.
    token: str


class MachineTokenListResponse(BaseModel):
    items: list[MachineTokenResponse]


class LastPullResponse(BaseModel):
    at: datetime
    version_id: UUID
    version_number: int


class LastRunResponse(BaseModel):
    at: datetime
    version_number: int
    status: str
    step: int
    total: int
    exit_code: int
    os: str | None
    # DRIFT_SPEC D5: the steps a check found would change; empty otherwise.
    drifted: list[int] = []


class MachineResponse(BaseModel):
    # Opaque; pass it back as `?identity=` for the timeline.
    identity: str
    kind: str
    # The network rather than the address for an anonymous pull of a public playbook.
    address: str | None
    username: str | None
    token_name: str | None
    pulls: int
    last_pull: LastPullResponse | None
    last_run: LastRunResponse | None
    last_seen_at: datetime


class MachineListResponse(BaseModel):
    items: list[MachineResponse]


class TimelineEntryResponse(BaseModel):
    type: str
    at: datetime
    version_id: UUID
    version_number: int
    address: str | None
    cached: bool | None
    user_agent: str | None
    status: str | None
    step: int | None
    total: int | None
    exit_code: int | None
    seconds: int | None
    os: str | None
    # DRIFT_SPEC D5: the steps a check found would change; empty otherwise.
    drifted: list[int] = []


class TimelineResponse(BaseModel):
    items: list[TimelineEntryResponse]


def _token(found: MachineTokenDTO) -> MachineTokenResponse:
    return MachineTokenResponse(
        id=found.id,
        name=found.name,
        prefix=found.prefix,
        all_playbooks=found.all_playbooks,
        playbooks=[
            ScopedPlaybookResponse(id=UUID(playbook.id), title=playbook.title)
            for playbook in found.playbooks
        ],
        created_by=found.created_by,
        created_at=found.created_at,
        expires_at=found.expires_at,
        last_used_at=found.last_used_at,
        revoked_at=found.revoked_at,
        enroll_until=found.enroll_until,
        enrollments_left=found.enrollments_left,
        purpose=found.purpose,
        agent_labels=found.agent_labels,
    )


def _last_pull(found: LastPull | None) -> LastPullResponse | None:
    if found is None:
        return None
    return LastPullResponse(
        at=found.at, version_id=found.version_id.value, version_number=found.version_number
    )


def _last_run(found: LastRun | None) -> LastRunResponse | None:
    if found is None:
        return None
    return LastRunResponse(
        at=found.at,
        version_number=found.version_number,
        status=found.status.value,
        step=found.step,
        total=found.total,
        exit_code=found.exit_code,
        os=found.os,
        drifted=list(found.drifted),
    )


def _machine(found: Machine) -> MachineResponse:
    return MachineResponse(
        identity=found.key,
        kind=found.kind.value,
        address=found.address,
        username=found.username,
        token_name=found.token_name,
        pulls=found.pulls,
        last_pull=_last_pull(found.last_pull),
        last_run=_last_run(found.last_run),
        last_seen_at=found.last_seen_at,
    )


def _entry(found: TimelineEntry) -> TimelineEntryResponse:
    return TimelineEntryResponse(
        type=found.type,
        at=found.at,
        version_id=found.version_id.value,
        version_number=found.version_number,
        address=found.address,
        cached=found.cached,
        user_agent=found.user_agent,
        status=None if found.status is None else found.status.value,
        step=found.step,
        total=found.total,
        exit_code=found.exit_code,
        seconds=found.seconds,
        os=found.os,
        drifted=list(found.drifted),
    )


@router.get(
    "/workspaces/{workspace_id}/machine-tokens",
    responses=SCOPED,
    summary="The workspace's machine tokens",
)
async def list_machine_tokens(
    workspace_id: UUID, actor: CurrentPrincipal, tokens: FromDishka[ListMachineTokens]
) -> MachineTokenListResponse:
    """Admin or owner. Newest first, revoked and expired ones included; never the secret."""
    return MachineTokenListResponse(
        items=[_token(found) for found in await tokens.execute(actor, WorkspaceId(workspace_id))]
    )


@router.post(
    "/workspaces/{workspace_id}/machine-tokens",
    responses=SCOPED | CONFLICTS,
    status_code=status.HTTP_201_CREATED,
    summary="Create a machine token",
)
async def create_machine_token(
    workspace_id: UUID,
    actor: CurrentPrincipal,
    payload: MachineTokenRequest,
    create: FromDishka[CreateMachineToken],
) -> CreatedMachineTokenResponse:
    """Admin or owner. `token` is returned once. It opens `/pull` and run reports of the
    chosen playbooks - or all of the workspace's - and nothing else. `409 token_limit` past
    fifty active tokens; `422 invalid_token_scope` for a playbook outside the workspace.
    `agent_labels` (default false) decides whether an enrolling machine keeps its own labels."""
    created = await create.execute(
        actor,
        WorkspaceId(workspace_id),
        payload.name,
        playbook_ids=(
            None
            if payload.playbook_ids is None
            else [PlaybookId(playbook_id) for playbook_id in payload.playbook_ids]
        ),
        expires_in_days=payload.expires_in_days,
        agent_labels=payload.agent_labels,
    )
    return CreatedMachineTokenResponse(**_token(created.token).model_dump(), token=created.secret)


@router.post(
    "/workspaces/{workspace_id}/machine-tokens/onboarding",
    responses=SCOPED | CONFLICTS,
    status_code=status.HTTP_201_CREATED,
    summary="Create the token for connecting a first server",
)
async def create_onboarding_token(
    workspace_id: UUID, actor: CurrentPrincipal, create: FromDishka[CreateOnboardingToken]
) -> CreatedMachineTokenResponse:
    """Admin or owner (a personal workspace's owner). `token` is returned once. Named
    `Onboarding`, every playbook, no expiry; it enrols at most five machines within an hour, and
    the machines it enrolled keep working after that. Closes the window of the caller's earlier
    onboarding tokens in the workspace and revokes those that enrolled nothing. `409 token_limit`
    past fifty active tokens."""
    created = await create.execute(actor, WorkspaceId(workspace_id))
    return CreatedMachineTokenResponse(**_token(created.token).model_dump(), token=created.secret)


@router.delete(
    "/workspaces/{workspace_id}/machine-tokens/{token_id}",
    responses=SCOPED,
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Revoke a machine token",
)
async def revoke_machine_token(
    workspace_id: UUID,
    token_id: int,
    actor: CurrentPrincipal,
    revoke: FromDishka[RevokeMachineToken],
) -> None:
    """Admin or owner. Takes effect on the next pull."""
    await revoke.execute(actor, WorkspaceId(workspace_id), token_id)


@router.get(
    "/playbooks/{playbook_id}/machines",
    responses=SCOPED,
    summary="Which machines pull it, and how their runs went",
)
async def list_machines(
    playbook_id: UUID, actor: CurrentPrincipal, machines: FromDishka[ListMachines]
) -> MachineListResponse:
    """One row per identity seen in the last 90 days - a machine token, a member's token, or
    an address - most recently seen first, at most 200."""
    return MachineListResponse(
        items=[_machine(found) for found in await machines.execute(actor, PlaybookId(playbook_id))]
    )


@router.get(
    "/playbooks/{playbook_id}/machines/timeline",
    responses=SCOPED,
    summary="One machine's pulls and run reports",
)
async def machine_timeline(
    playbook_id: UUID,
    actor: CurrentPrincipal,
    timeline: FromDishka[MachineTimeline],
    identity: Annotated[str, Query(min_length=1, max_length=80)],
) -> TimelineResponse:
    """Newest first, at most 200, over the last 90 days."""
    return TimelineResponse(
        items=[
            _entry(found)
            for found in await timeline.execute(actor, PlaybookId(playbook_id), identity)
        ]
    )


class FixResponse(BaseModel):
    advisory: str
    cve: str | None
    summary: str
    fixed: str


class PackageVulnerabilitiesResponse(BaseModel):
    """`checked_at` null: not looked up yet, which is not the same as clean."""

    name: str
    version: str
    checked_at: datetime | None
    fixable: list[FixResponse]
    unfixed: int


class MachineVulnerabilitiesResponse(BaseModel):
    """`ecosystem` null: a distribution OSV does not cover, so nothing is looked up."""

    key: str
    kind: str
    reported_at: datetime
    os: str | None
    ecosystem: str | None
    packages: list[PackageVulnerabilitiesResponse]


class VulnerabilitiesResponse(BaseModel):
    items: list[MachineVulnerabilitiesResponse]


@router.get(
    "/playbooks/{playbook_id}/vulnerabilities",
    responses=SCOPED,
    summary="Known vulnerabilities in the packages its machines reported",
)
async def list_vulnerabilities(
    playbook_id: UUID, actor: CurrentPrincipal, vulnerabilities: FromDishka[ListVulnerabilities]
) -> VulnerabilitiesResponse:
    """`VULNERABILITIES_SPEC.md` V6. Per machine, its latest report with packages in the last 30
    days; per package, the advisories with a fixed version and the count without one."""
    found = await vulnerabilities.execute(actor, PlaybookId(playbook_id))
    return VulnerabilitiesResponse(
        items=[
            MachineVulnerabilitiesResponse(
                key=machine.reported.key,
                kind=machine.reported.kind,
                reported_at=machine.reported.reported_at,
                os=machine.reported.os,
                ecosystem=machine.reported.ecosystem,
                packages=[
                    PackageVulnerabilitiesResponse(
                        name=package.name,
                        version=package.version,
                        checked_at=None if scan is None else scan.scanned_at,
                        fixable=[]
                        if scan is None
                        else [
                            FixResponse(
                                advisory=fix.advisory,
                                cve=fix.cve,
                                summary=fix.summary,
                                fixed=fix.fixed,
                            )
                            for fix in scan.assessment.fixable
                        ],
                        unfixed=0 if scan is None else scan.assessment.unfixed,
                    )
                    for package, scan in machine.scans
                ],
            )
            for machine in found
        ]
    )


class RunCounts(BaseModel):
    ok: int
    clean: int
    drift: int
    failed: int


class DayStatsResponse(BaseModel):
    day: str
    fetches: int
    identities: int
    runs: RunCounts
    seconds_median: float | None
    seconds_p95: float | None


class PeriodTotalsResponse(BaseModel):
    fetches: int
    identities: int
    runs: int
    finished: int


class PlaybookStatsResponse(BaseModel):
    days: list[DayStatsResponse]
    current: PeriodTotalsResponse
    previous: PeriodTotalsResponse


@router.get(
    "/playbooks/{playbook_id}/stats",
    responses=SCOPED,
    summary="Fetches and runs per day, and the totals against the period before",
)
async def playbook_stats(
    playbook_id: UUID,
    actor: CurrentPrincipal,
    stats: FromDishka[GetPlaybookStats],
    days: Annotated[int, Query(ge=1, le=MAX_DAYS)] = 30,
    tz: Annotated[str, Query(min_length=1, max_length=64)] = "UTC",
) -> PlaybookStatsResponse:
    """View. One entry per day of the window in `tz`, zeros included; run counts are counts of
    the kept reports (100 per version)."""
    found = await stats.execute(actor, PlaybookId(playbook_id), days=days, zone=tz)
    return PlaybookStatsResponse(
        days=[
            DayStatsResponse(
                day=entry.day.isoformat(),
                fetches=entry.fetches,
                identities=entry.identities,
                runs=RunCounts(**entry.runs),
                seconds_median=entry.seconds_median,
                seconds_p95=entry.seconds_p95,
            )
            for entry in found.days
        ],
        current=PeriodTotalsResponse(
            fetches=found.current.fetches,
            identities=found.current.identities,
            runs=found.current.runs,
            finished=found.current.finished,
        ),
        previous=PeriodTotalsResponse(
            fetches=found.previous.fetches,
            identities=found.previous.identities,
            runs=found.previous.runs,
            finished=found.previous.finished,
        ),
    )
