"""Machine inventories and fleet search (`MACHINE_INSIGHT_PLAN` 4.2)."""

import re
from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, Query, Request, Response, status
from pydantic import BaseModel

from src.app.application.fleet.inventory import (
    FleetConsistency,
    FleetSearch,
    MachineInventory,
    RequestScan,
    StoreInventory,
)
from src.app.domain.fleet.inventory import SEARCH_PAGE, InvalidInventoryError
from src.app.domain.workspaces.value_objects import WorkspaceId
from src.app.presentation.api.v1.dependencies.auth import CurrentPrincipal
from src.app.presentation.api.v1.responses import (
    COMMON_ERRORS,
    FORBIDDEN,
    MAY_BE_MISSING,
    REQUIRES_TOKEN,
)

router = APIRouter(tags=["inventory"], route_class=DishkaRoute, responses=COMMON_ERRORS)

_VERSION = re.compile(r"^(<=|>=|=|<|>)\s*([A-Za-z0-9][A-Za-z0-9.+:~_-]{0,199})$")


def _bearer(request: Request) -> str | None:
    scheme, _, value = request.headers.get("authorization", "").partition(" ")
    return value.strip() or None if scheme.lower() == "bearer" else None


class InventoryCountsResponse(BaseModel):
    packages: int
    upgradable: int
    security_upgradable: int
    autoremovable: int
    python: int
    node: int
    containers: int
    images: int
    reboot_required: bool


class InventoryResponse(BaseModel):
    machine_id: UUID
    scanned_at: datetime
    duration_ms: int
    counts: InventoryCountsResponse
    errors: dict[str, str]
    sections: dict[str, Any]


class SearchHitResponse(BaseModel):
    machine_id: UUID
    machine_name: str
    version: str
    location: str
    detail: dict[str, Any]


class SearchGroupResponse(BaseModel):
    kind: str
    name: str
    hits: list[SearchHitResponse]


class ConsistencyGroupResponse(BaseModel):
    value: str
    machines: int


class ConsistencyMachineResponse(BaseModel):
    id: UUID
    name: str


class ConsistencyRowResponse(BaseModel):
    name: str
    majority: str | None
    off_majority: int
    versions: dict[UUID, str | None]


class ConsistencyResponse(BaseModel):
    label: str
    groups: list[ConsistencyGroupResponse]
    value: str | None
    machines: list[ConsistencyMachineResponse]
    without_inventory: int
    rows: list[ConsistencyRowResponse]
    more_rows: bool


class SearchResponse(BaseModel):
    items: list[SearchGroupResponse]
    total: int
    page: int
    page_size: int


@router.post(
    "/agent/inventory",
    status_code=status.HTTP_202_ACCEPTED,
    responses=REQUIRES_TOKEN,
    summary="Send what is installed on this server",
)
async def store_inventory(request: Request, store: FromDishka[StoreInventory]) -> Response:
    """One gzip (or plain) JSON document, at most 2 MiB as sent and 8 MiB unpacked. The
    `Authorization: Bearer ssmc_…` credential of the machine; one per 5 minutes."""
    encoding = request.headers.get("content-encoding", "identity").strip().lower()
    if encoding not in ("gzip", "identity"):
        raise InvalidInventoryError("content-encoding")
    await store.execute(_bearer(request), await request.body(), gzipped=encoding == "gzip")
    return Response(status_code=status.HTTP_202_ACCEPTED)


@router.get(
    "/machines/{machine_id}/inventory",
    response_model=InventoryResponse,
    responses=FORBIDDEN | MAY_BE_MISSING,
    summary="What the last deep scan found on a machine",
)
async def machine_inventory(
    machine_id: UUID,
    actor: CurrentPrincipal,
    inventory: FromDishka[MachineInventory],
    section: Annotated[
        Literal[
            "packages",
            "kernels",
            "python",
            "node",
            "containers",
            "images",
            "reboot_required",
            "last_used",
        ]
        | None,
        Query(),
    ] = None,
) -> InventoryResponse:
    record, sections = await inventory.get(actor, machine_id, section)
    return InventoryResponse(
        machine_id=machine_id,
        scanned_at=record.scanned_at,
        duration_ms=record.duration_ms,
        counts=InventoryCountsResponse.model_validate(record.counts, from_attributes=True),
        errors=record.errors,
        sections=sections,
    )


@router.post(
    "/machines/{machine_id}/scan",
    status_code=status.HTTP_202_ACCEPTED,
    responses=FORBIDDEN | MAY_BE_MISSING,
    summary="Ask the agent for a deep scan at its next heartbeat",
)
async def request_scan(
    machine_id: UUID, actor: CurrentPrincipal, scan: FromDishka[RequestScan]
) -> Response:
    await scan.execute(actor, machine_id)
    return Response(status_code=status.HTTP_202_ACCEPTED)


@router.get(
    "/workspaces/{workspace_id}/fleet/search",
    response_model=SearchResponse,
    responses=FORBIDDEN,
    summary="Which machines have a package, library or container",
)
async def search_fleet(
    workspace_id: UUID,
    actor: CurrentPrincipal,
    search: FromDishka[FleetSearch],
    q: Annotated[str, Query(min_length=1, max_length=100)],
    kind: Annotated[
        Literal["package", "python", "node", "container", "image"] | None, Query()
    ] = None,
    version: Annotated[
        str | None,
        Query(max_length=210, description="`=1.2`, `<1.2`, `<=1.2`, `>1.2` or `>=1.2`"),
    ] = None,
    page: Annotated[int, Query(ge=1, le=1000)] = 1,
) -> SearchResponse:
    wanted = None
    if version is not None:
        matched = _VERSION.match(version.strip())
        if matched is None:
            raise InvalidInventoryError("version")
        wanted = (matched.group(1), matched.group(2))
    groups, total = await search.search(actor, WorkspaceId(workspace_id), q, kind, wanted, page)
    return SearchResponse(
        items=[
            SearchGroupResponse(
                kind=group.kind,
                name=group.name,
                hits=[
                    SearchHitResponse.model_validate(hit, from_attributes=True)
                    for hit in group.hits
                ],
            )
            for group in groups
        ],
        total=total,
        page=page,
        page_size=SEARCH_PAGE,
    )


@router.get(
    "/workspaces/{workspace_id}/fleet/consistency",
    response_model=ConsistencyResponse,
    responses=FORBIDDEN,
    summary="Which packages differ between the machines of one label value",
)
async def fleet_consistency(
    workspace_id: UUID,
    actor: CurrentPrincipal,
    compare: FromDishka[FleetConsistency],
    label: Annotated[str, Query(min_length=1, max_length=63)],
    value: Annotated[str | None, Query(min_length=1, max_length=63)] = None,
) -> ConsistencyResponse:
    """Machines that carry `label` and have sent an inventory, grouped by its value;
    for `value` (the largest group when none) the packages whose version differs between machines or
    that some machine lacks, most disagreement first. `versions` is null where a machine lacks the
    package; `majority` is the version most machines hold."""
    data, rows = await compare.compare(actor, WorkspaceId(workspace_id), label, value)
    return ConsistencyResponse(
        label=label,
        groups=[
            ConsistencyGroupResponse(value=item.value, machines=item.machines)
            for item in data.groups
        ],
        value=data.value,
        machines=[
            ConsistencyMachineResponse(id=machine_id, name=name)
            for machine_id, name in data.members
        ],
        without_inventory=data.without_inventory,
        rows=[
            ConsistencyRowResponse(
                name=row.name,
                majority=row.majority,
                off_majority=row.off_majority,
                versions=row.cells,
            )
            for row in rows
        ],
        more_rows=data.more_rows,
    )
