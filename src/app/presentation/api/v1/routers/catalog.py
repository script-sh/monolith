"""The public catalog (`CATALOG_SPEC.md`): no credentials, read-only."""

from typing import Annotated, Literal
from uuid import UUID

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, Query, Request

from src.app.application.catalog.use_cases import BrowseCatalog, ReadCatalogEntry
from src.app.application.common.ports.catalog_reader import CatalogQuery, CatalogSort
from src.app.core.config.settings import Settings
from src.app.presentation.api.client_ip import resolve_client_ip
from src.app.presentation.api.v1.responses import COMMON_ERRORS, MAY_BE_MISSING, THROTTLED
from src.app.presentation.api.v1.schemas.catalog_schemas import (
    CatalogDetailResponse,
    CatalogItemResponse,
    CatalogPageResponse,
)

router = APIRouter(
    prefix="/catalog", tags=["catalog"], route_class=DishkaRoute, responses=COMMON_ERRORS
)


@router.get("", responses=THROTTLED, summary="Public playbooks their owners listed")
async def browse_catalog(
    request: Request,
    browse: FromDishka[BrowseCatalog],
    settings: FromDishka[Settings],
    q: Annotated[str | None, Query(max_length=100)] = None,
    tag: Annotated[str | None, Query(max_length=32)] = None,
    os_target: Annotated[str | None, Query(max_length=30)] = None,
    author: Annotated[str | None, Query(max_length=50)] = None,
    sort: Literal["popular", "recent"] = "popular",
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
    offset: Annotated[int, Query(ge=0, le=10_000)] = 0,
) -> CatalogPageResponse:
    """L3-L5: `popular` is pulls in the last 30 days. Only what an anonymous fork would be allowed
    to read; nothing here is vetted, and the pull still applies IP rules and link limits (L9)."""
    items, total = await browse.execute(
        CatalogQuery(
            q=q.strip() or None if q else None,
            tag=tag.strip().casefold() or None if tag else None,
            os_target=os_target,
            author=author.strip().casefold() or None if author else None,
            sort=CatalogSort(sort),
            limit=limit,
            offset=offset,
        ),
        client_ip=resolve_client_ip(request, settings.platform.trusted_proxy_hops),
    )
    return CatalogPageResponse(items=[CatalogItemResponse.of(item) for item in items], total=total)


@router.get(
    "/{playbook_id}",
    responses=MAY_BE_MISSING | THROTTLED,
    summary="A listed playbook with its current steps",
)
async def read_catalog_entry(
    playbook_id: UUID,
    request: Request,
    read: FromDishka[ReadCatalogEntry],
    settings: FromDishka[Settings],
) -> CatalogDetailResponse:
    """L6: `404 catalog_entry_not_found` for anything not listed, or no longer qualifying."""
    detail = await read.execute(
        playbook_id, client_ip=resolve_client_ip(request, settings.platform.trusted_proxy_hops)
    )
    return CatalogDetailResponse.from_detail(detail)
