from datetime import datetime
from typing import TYPE_CHECKING, Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from src.app.application.catalog.use_cases import CatalogDetailDTO, ListingDTO
    from src.app.application.common.ports.catalog_reader import CatalogItem


class ListingResponse(BaseModel):
    listed: bool
    listed_at: datetime | None

    @classmethod
    def of(cls, listing: ListingDTO) -> ListingResponse:
        return cls(listed=listing.listed, listed_at=listing.listed_at)


class CatalogAuthorResponse(BaseModel):
    kind: Literal["user", "organization"]
    name: str


class CatalogItemResponse(BaseModel):
    playbook_id: UUID
    title: str
    author: CatalogAuthorResponse
    tags: list[str]
    targets: list[str]
    os_target: Annotated[str | None, Field(json_schema_extra={"deprecated": True})]
    version_id: UUID
    version_number: int
    step_count: int
    published_at: datetime
    pulls_30d: int
    forks: int

    @classmethod
    def of(cls, item: CatalogItem) -> CatalogItemResponse:
        return cls(
            playbook_id=item.playbook_id,
            title=item.title,
            author=CatalogAuthorResponse(
                kind="user" if item.author_kind == "personal" else "organization",
                name=item.author_name,
            ),
            tags=list(item.tags),
            targets=list(item.targets),
            os_target=item.targets[0] if len(item.targets) == 1 else None,
            version_id=item.version_id,
            version_number=item.version_number,
            step_count=item.step_count,
            published_at=item.published_at,
            pulls_30d=item.pulls_30d,
            forks=item.forks,
        )


class CatalogPageResponse(BaseModel):
    items: list[CatalogItemResponse]
    total: int


class CatalogStepResponse(BaseModel):
    index: int
    hash_id: str
    payload: dict[str, Any]
    context: dict[str, Any]


class CatalogReviewResponse(BaseModel):
    verdict: str
    risk_score: int | None
    summary: str | None


class CatalogDetailResponse(CatalogItemResponse):
    steps: list[CatalogStepResponse]
    required_variables: list[str]
    review: CatalogReviewResponse | None

    @classmethod
    def from_detail(cls, detail: CatalogDetailDTO) -> CatalogDetailResponse:
        return cls(
            **CatalogItemResponse.of(detail.item).model_dump(),
            steps=[
                CatalogStepResponse(
                    index=step.index,
                    hash_id=step.hash_id,
                    payload=dict(step.payload),
                    context=dict(step.context),
                )
                for step in detail.steps
            ],
            required_variables=list(detail.required_variables),
            review=None
            if detail.review is None
            else CatalogReviewResponse(
                verdict=detail.review.verdict,
                risk_score=detail.review.risk_score,
                summary=detail.review.summary,
            ),
        )
