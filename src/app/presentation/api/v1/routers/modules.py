from typing import Any

from fastapi import APIRouter, Response
from pydantic import BaseModel, TypeAdapter

from src.app.domain.steps.catalog import CATALOG
from src.app.presentation.api.v1.responses import COMMON_ERRORS

router = APIRouter(prefix="/modules", tags=["playbooks"], responses=COMMON_ERRORS)


class ModuleResponse(BaseModel):
    name: str
    summary: str
    example: dict[str, Any]
    # The module's JSON Schema exactly as the API validates a step against it.
    json_schema: dict[str, Any]


class ModuleListResponse(BaseModel):
    items: list[ModuleResponse]


_LISTING = ModuleListResponse(
    items=[
        ModuleResponse(
            name=info.name.value,
            summary=info.summary,
            example=info.example,
            json_schema=TypeAdapter(info.model).json_schema(),
        )
        for info in CATALOG
    ]
)


@router.get("", summary="The step modules, with a schema and an example for each")
async def list_modules(response: Response) -> ModuleListResponse:
    """No credentials: this describes the API, not anybody's data. In the order a menu should
    offer them, typed modules first and `raw_shell` last."""
    response.headers["Cache-Control"] = "public, max-age=3600"
    return _LISTING
