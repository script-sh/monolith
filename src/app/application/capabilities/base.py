from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Any, ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict

if TYPE_CHECKING:
    from src.app.application.common.policies.access_policy import OperatorPrincipal
    from src.app.domain.operators.operator import RiskClass


class CapabilityModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Capability[In: CapabilityModel, Out: CapabilityModel](ABC):
    name: ClassVar[str]
    summary: ClassVar[str]
    risk: ClassVar[RiskClass]
    input_model: ClassVar[type[CapabilityModel]]
    output_model: ClassVar[type[CapabilityModel]]
    fact_fields: ClassVar[tuple[str, ...]] = ()
    spends_model: ClassVar[bool] = False
    stores_nothing: ClassVar[bool] = False
    machine_paths: ClassVar[tuple[tuple[str, ...], ...]] = ()
    machine_action: ClassVar[bool] = False
    rollout_field: ClassVar[str | None] = None

    @classmethod
    def machines_read(cls, output: dict[str, Any]) -> frozenset[UUID]:
        """The machines whose own reports this output carries, found at `machine_paths`: a
        path walks keys, and a list on the way is walked item by item."""
        found: set[UUID] = set()
        for path in cls.machine_paths:
            found.update(_ids_at(output, path))
        return frozenset(found)

    @abstractmethod
    async def __call__(self, caller: OperatorPrincipal, request: In) -> Out: ...


def _ids_at(value: object, path: tuple[str, ...]) -> list[UUID]:
    if isinstance(value, list):
        return [found for item in value for found in _ids_at(item, path)]
    if not path:
        try:
            return [UUID(str(value))]
        except ValueError:
            return []
    if not isinstance(value, dict):
        return []
    return _ids_at(value.get(path[0]), path[1:])
