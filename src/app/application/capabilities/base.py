from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, ClassVar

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

    @abstractmethod
    async def __call__(self, caller: OperatorPrincipal, request: In) -> Out: ...
