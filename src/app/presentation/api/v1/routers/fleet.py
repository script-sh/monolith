"""The fleet (`FLEET_SPEC.md`): an agent enrols and checks in; members see and label machines."""

from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, Query, Request, status
from pydantic import BaseModel, Field

from src.app.application.fleet.use_cases import EnrolMachine, Fleet, Heartbeat
from src.app.core.config.settings import Settings
from src.app.domain.fleet.machine import (
    MAX_LABELS,
    MAX_NAME,
    MachineDetail,
    MachineListing,
    MachineQuery,
    Selector,
    as_texts,
)
from src.app.domain.workspaces.value_objects import WorkspaceId
from src.app.presentation.api.client_ip import resolve_client_ip
from src.app.presentation.api.v1.dependencies.auth import CurrentPrincipal
from src.app.presentation.api.v1.responses import (
    COMMON_ERRORS,
    CONFLICTS,
    FORBIDDEN,
    MAY_BE_MISSING,
    REQUIRES_TOKEN,
)

router = APIRouter(tags=["fleet"], route_class=DishkaRoute, responses=COMMON_ERRORS)

_Label = Annotated[str, Field(max_length=130)]


def _bearer(request: Request) -> str | None:
    scheme, _, value = request.headers.get("authorization", "").partition(" ")
    return value.strip() or None if scheme.lower() == "bearer" else None


class EnrolRequest(BaseModel):
    name: Annotated[str, Field(min_length=1, max_length=MAX_NAME)]
    labels: Annotated[list[_Label], Field(max_length=MAX_LABELS)] = []
    agent_version: Annotated[str | None, Field(max_length=64)] = None
    facts: dict[str, Any] | None = None


class EnrolResponse(BaseModel):
    machine_id: UUID
    # Shown once (E2): the agent stores it; the server keeps only its hash.
    credential: str
    # The labels the machine was enrolled with: the ones it sent when its token lets it choose
    # (`agent_labels`), none otherwise - an admin sets them.
    labels: list[str]


class HeartbeatRequest(BaseModel):
    agent_version: Annotated[str | None, Field(max_length=64)] = None
    facts: dict[str, Any] | None = None


class MachineTokenRef(BaseModel):
    id: int
    name: str


class MachinePlaybookResponse(BaseModel):
    playbook_id: UUID
    title: str
    version_id: UUID
    version_number: int
    current: bool
    last_at: datetime
    via: Literal["pull", "apply"]


class MachineSummaryResponse(BaseModel):
    id: UUID
    workspace_id: UUID
    name: str
    labels: dict[str, str]
    os: str | None
    arch: str | None
    agent_version: str | None
    enrolled_at: datetime
    last_seen_at: datetime | None
    online: bool
    revoked_at: datetime | None
    token: MachineTokenRef | None
    playbooks: list[MachinePlaybookResponse]


class MachineResponse(MachineSummaryResponse):
    facts: dict[str, Any] | None
    facts_at: datetime | None
    last_address: str | None


class MachinePageResponse(BaseModel):
    items: list[MachineSummaryResponse]
    total: int


class MachineUpdateRequest(BaseModel):
    name: Annotated[str | None, Field(min_length=1, max_length=MAX_NAME)] = None
    labels: Annotated[list[_Label] | None, Field(max_length=MAX_LABELS)] = None


def _summary_fields(listing: MachineListing) -> dict[str, Any]:
    machine = listing.machine
    return {
        "id": machine.id,
        "workspace_id": machine.workspace_id.value,
        "name": machine.name,
        "labels": machine.labels,
        "os": " ".join(part for part in (machine.facts_os_id, machine.facts_os_version_id) if part)
        or None,
        "arch": machine.facts_arch or None,
        "agent_version": machine.agent_version,
        "enrolled_at": machine.enrolled_at,
        "last_seen_at": machine.last_seen_at,
        "online": machine.online(datetime.now(UTC)),
        "revoked_at": machine.revoked_at,
        "token": None
        if machine.token_id is None or listing.token_name is None
        else MachineTokenRef(id=machine.token_id, name=listing.token_name),
        "playbooks": [
            MachinePlaybookResponse(
                playbook_id=item.playbook_id,
                title=item.title,
                version_id=item.version_id,
                version_number=item.version_number,
                current=item.current,
                last_at=item.last_at,
                via="apply" if item.via == "apply" else "pull",
            )
            for item in listing.playbooks
        ],
    }


def _detail(detail: MachineDetail) -> MachineResponse:
    machine = detail.listing.machine
    return MachineResponse(
        **_summary_fields(detail.listing),
        facts=detail.facts,
        facts_at=machine.facts_at,
        last_address=machine.last_address,
    )


@router.post(
    "/agent/enroll",
    responses=REQUIRES_TOKEN | CONFLICTS,
    status_code=status.HTTP_201_CREATED,
    summary="Enrol this server with a machine token",
)
async def enroll(
    request: Request,
    payload: EnrolRequest,
    enrol: FromDishka[EnrolMachine],
    settings: FromDishka[Settings],
) -> EnrolResponse:
    """`FLEET_SPEC.md` E2: `Authorization: Bearer ssmt_…`. The credential is returned once.
    Ten enrolments per address and sixty per token every ten minutes (`429`, failing closed).
    `labels` are kept only when the token's `agent_labels` is on."""
    enrolled = await enrol.execute(
        _bearer(request),
        name=payload.name,
        labels=payload.labels,
        facts=payload.facts,
        agent_version=payload.agent_version,
        client_ip=resolve_client_ip(request, settings.platform.trusted_proxy_hops),
    )
    return EnrolResponse(
        machine_id=enrolled.machine_id,
        credential=enrolled.credential,
        labels=as_texts(enrolled.labels),
    )


@router.post(
    "/agent/heartbeat",
    responses=REQUIRES_TOKEN,
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Tell the platform this server is alive, and what it is",
)
async def heartbeat(
    request: Request,
    payload: HeartbeatRequest,
    beat: FromDishka[Heartbeat],
    settings: FromDishka[Settings],
) -> None:
    """E7: `Authorization: Bearer ssmc_…`. Facts only when they changed or six hours passed."""
    await beat.execute(
        _bearer(request),
        client_ip=resolve_client_ip(request, settings.platform.trusted_proxy_hops),
        agent_version=payload.agent_version,
        facts=payload.facts,
    )


@router.get(
    "/workspaces/{workspace_id}/machines",
    responses=FORBIDDEN,
    summary="The workspace's enrolled machines",
)
async def list_machines(
    workspace_id: UUID,
    actor: CurrentPrincipal,
    fleet: FromDishka[Fleet],
    selector: Annotated[str | None, Query(max_length=1000)] = None,
    q: Annotated[str | None, Query(max_length=100)] = None,
    status_: Annotated[
        Literal["online", "offline", "revoked"] | None, Query(alias="status")
    ] = None,
    playbook_id: UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> MachinePageResponse:
    """`selector=role=web,env=prod` matches machines carrying every pair (E14). `playbook_id`
    keeps the machines that pulled or applied that playbook in the last 30 days, before the
    page is cut."""
    items, total = await fleet.browse(
        actor,
        WorkspaceId(workspace_id),
        MachineQuery(
            selector=Selector.parse(selector),
            text=q.strip() if q and q.strip() else None,
            status=status_,
            limit=limit,
            offset=offset,
            playbook_id=playbook_id,
        ),
    )
    return MachinePageResponse(
        items=[MachineSummaryResponse(**_summary_fields(item)) for item in items], total=total
    )


@router.get(
    "/machines/{machine_id}",
    responses=FORBIDDEN | MAY_BE_MISSING,
    summary="One machine with its facts",
)
async def get_machine(
    machine_id: UUID, actor: CurrentPrincipal, fleet: FromDishka[Fleet]
) -> MachineResponse:
    return _detail(await fleet.get(actor, machine_id))


@router.patch(
    "/machines/{machine_id}",
    responses=FORBIDDEN | MAY_BE_MISSING,
    summary="Rename a machine or replace its labels",
)
async def update_machine(
    machine_id: UUID,
    payload: MachineUpdateRequest,
    actor: CurrentPrincipal,
    fleet: FromDishka[Fleet],
) -> MachineResponse:
    return _detail(await fleet.update(actor, machine_id, name=payload.name, labels=payload.labels))


@router.delete(
    "/machines/{machine_id}",
    responses=FORBIDDEN | MAY_BE_MISSING,
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Revoke a machine",
)
async def revoke_machine(
    machine_id: UUID, actor: CurrentPrincipal, fleet: FromDishka[Fleet]
) -> None:
    """E4: its credential stops working at once; the row and its history stay."""
    await fleet.revoke(actor, machine_id)
