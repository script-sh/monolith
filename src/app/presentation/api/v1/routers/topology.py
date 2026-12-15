"""The service map: who talks to whom (`MACHINE_INSIGHT_PLAN` 13)."""

from datetime import datetime
from uuid import UUID

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, status
from pydantic import BaseModel

from src.app.application.fleet.topology import FleetTopology, RefreshTopology
from src.app.domain.workspaces.value_objects import WorkspaceId
from src.app.presentation.api.v1.dependencies.auth import CurrentPrincipal
from src.app.presentation.api.v1.responses import COMMON_ERRORS, FORBIDDEN

router = APIRouter(tags=["topology"], route_class=DishkaRoute, responses=COMMON_ERRORS)


class TopologyNodeResponse(BaseModel):
    id: str
    kind: str
    label: str
    machine_id: UUID | None
    online: bool | None
    score: int | None
    grade: str | None
    labels: dict[str, str]
    observed_at: datetime | None


class TopologyEdgeResponse(BaseModel):
    source: str
    target: str
    port: int
    count: int


class TopologyResponse(BaseModel):
    nodes: list[TopologyNodeResponse]
    edges: list[TopologyEdgeResponse]
    observed: int
    total: int


class RefreshResponse(BaseModel):
    requested: int


@router.get(
    "/workspaces/{workspace_id}/fleet/topology",
    response_model=TopologyResponse,
    responses=FORBIDDEN,
    summary="Which machines talk to which",
)
async def fleet_topology(
    workspace_id: UUID, actor: CurrentPrincipal, topology: FromDishka[FleetTopology]
) -> TopologyResponse:
    """Built from each machine's latest `connections` inspection (kept 24 hours). A peer address
    that exactly one machine claims is that machine; an address two machines claim names nobody;
    the rest is drawn as the internet per port or an unknown internal network per /24. `observed`
    counts machines whose answer is in the graph, out of `total`."""
    view = await topology.of(actor, WorkspaceId(workspace_id))
    nodes = []
    for node in view.topology.nodes:
        machine = None if node.machine_id is None else view.machines.get(node.machine_id)
        nodes.append(
            TopologyNodeResponse(
                id=node.id,
                kind=node.kind,
                label=node.label,
                machine_id=node.machine_id,
                online=None if machine is None else machine.online,
                score=None if machine is None else machine.score,
                grade=None if machine is None else machine.grade,
                labels={} if machine is None else machine.labels,
                observed_at=None if machine is None else machine.observed_at,
            )
        )
    return TopologyResponse(
        nodes=nodes,
        edges=[
            TopologyEdgeResponse(source=e.source, target=e.target, port=e.port, count=e.count)
            for e in view.topology.edges
        ],
        observed=view.observed,
        total=view.total,
    )


@router.post(
    "/workspaces/{workspace_id}/fleet/topology/refresh",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=RefreshResponse,
    responses=FORBIDDEN,
    summary="Ask every machine for its connections",
)
async def refresh_topology(
    workspace_id: UUID, actor: CurrentPrincipal, refresh: FromDishka[RefreshTopology]
) -> RefreshResponse:
    """Editor. Queues one `connections` inspection on every machine that can run one; the agents
    answer at their next job poll, so the map fills in within seconds. `429` after 6 requests a
    minute, `422 no_machines` when none can."""
    return RefreshResponse(requested=await refresh.execute(actor, WorkspaceId(workspace_id)))
