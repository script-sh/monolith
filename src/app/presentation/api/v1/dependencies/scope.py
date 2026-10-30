from typing import Annotated
from uuid import UUID

from fastapi import Query

from src.app.domain.workspaces.value_objects import WorkspaceId

# Omitted means the caller's personal workspace (WORKSPACES_SPEC K9), so a client that has never
# heard of workspaces keeps seeing exactly what it saw before.
WorkspaceFilter = Annotated[UUID | None, Query(alias="workspace")]


def workspace_scope(raw: UUID | None) -> WorkspaceId | None:
    return None if raw is None else WorkspaceId(raw)
