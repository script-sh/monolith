from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from src.app.core.errors.base import NotFoundError, ValidationError

if TYPE_CHECKING:
    import uuid
    from datetime import datetime

    from src.app.domain.fleet.hygiene import Recommendation
    from src.app.domain.workspaces.value_objects import WorkspaceId


@dataclass(frozen=True, slots=True)
class StoredRecommendation:
    machine_id: uuid.UUID
    rule: str
    subject: str
    group: str
    confidence: str
    evidence: dict[str, Any]
    step: dict[str, Any] | None
    saves_mb: int | None
    evidence_key: str
    computed_at: datetime
    dismissed: bool = False


@dataclass(frozen=True, slots=True)
class RuleTotal:
    rule: str
    group: str
    machines: int
    findings: int
    saves_mb: int


class RecommendationStore(ABC):
    @abstractmethod
    async def replace(
        self,
        machine_id: uuid.UUID,
        workspace_id: WorkspaceId,
        found: list[Recommendation],
        computed_at: datetime,
    ) -> None: ...

    @abstractmethod
    async def of_machine(
        self, machine_id: uuid.UUID, group: str | None, *, include_dismissed: bool
    ) -> list[StoredRecommendation]: ...

    @abstractmethod
    async def get(
        self, machine_id: uuid.UUID, rule: str, subject: str
    ) -> StoredRecommendation | None: ...

    @abstractmethod
    async def dismiss(
        self,
        machine_id: uuid.UUID,
        recommendation: StoredRecommendation,
        user_id: int,
        reason: str | None,
        at: datetime,
    ) -> None: ...

    @abstractmethod
    async def totals(self, workspace_id: WorkspaceId) -> list[RuleTotal]: ...

    @abstractmethod
    async def in_workspace(
        self,
        workspace_id: WorkspaceId,
        rule: str,
        subjects: list[str],
        machine_ids: list[uuid.UUID],
    ) -> list[StoredRecommendation]: ...


class ManagedPackages(ABC):
    @abstractmethod
    async def of(self, machine_id: uuid.UUID, since: datetime) -> frozenset[str]: ...


class RecommendationNotFoundError(NotFoundError):
    code = "recommendation_not_found"

    def __init__(self) -> None:
        super().__init__("This machine has no such recommendation.")


class RecommendationWithoutStepError(ValidationError):
    code = "recommendation_without_step"

    def __init__(self, rule: str) -> None:
        super().__init__(f"The {rule} recommendation is advice; it has no step to draft.")
