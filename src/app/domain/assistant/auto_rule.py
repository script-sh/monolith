from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class AutoRule(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,62}$")]
    workspace_id: UUID
    version_id: UUID
    machine_ids: Annotated[frozenset[UUID], Field(min_length=1, max_length=5)]
