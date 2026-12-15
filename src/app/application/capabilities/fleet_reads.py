from __future__ import annotations

import uuid
from datetime import date
from typing import TYPE_CHECKING, Annotated, ClassVar, Final, Literal

from pydantic import Field

from src.app.application.capabilities.base import Capability, CapabilityModel
from src.app.application.capabilities.machine_insight import safe
from src.app.domain.operators.errors import OperatorRefusedError
from src.app.domain.operators.operator import RiskClass

if TYPE_CHECKING:
    from src.app.application.common.policies.access_policy import OperatorPrincipal
    from src.app.application.fleet.health import FleetHealth
    from src.app.application.fleet.inventory import FleetConsistency, FleetSearch

MAX_GROUPS: Final = 12
MAX_VERSIONS: Final = 8
MAX_NAMES: Final = 10
MAX_ROWS: Final = 25


def _whole_fleet(caller: OperatorPrincipal) -> None:
    if caller.selector is not None:
        raise OperatorRefusedError(
            "out_of_scope",
            "This reads the whole workspace's fleet, which an operator limited to a machine "
            "selector may not see.",
            bound="selector",
        )


class FleetHealthInput(CapabilityModel):
    days: Annotated[int, Field(ge=1, le=30)] = 14


class WorstOut(CapabilityModel):
    machine_id: uuid.UUID
    name: str
    score: int


class DayOut(CapabilityModel):
    day: date
    score: int


class FleetHealthOut(CapabilityModel):
    machines: int
    scored: int
    average: int | None
    grades: dict[str, int]
    categories: dict[str, int]
    worst: list[WorstOut]
    trend: list[DayOut]


class GetFleetHealth(Capability[FleetHealthInput, FleetHealthOut]):
    name: ClassVar[str] = "get_fleet_health"
    summary: ClassVar[str] = (
        "The health of the whole fleet: how many machines, the average score, how many per "
        "grade, the average per category, the five worst machines and the daily trend."
    )
    risk: ClassVar[RiskClass] = RiskClass.READ
    input_model: ClassVar[type[CapabilityModel]] = FleetHealthInput
    output_model: ClassVar[type[CapabilityModel]] = FleetHealthOut
    machine_paths: ClassVar[tuple[tuple[str, ...], ...]] = (("worst", "machine_id"),)

    def __init__(self, health: FleetHealth) -> None:
        self._health = health

    async def __call__(
        self, caller: OperatorPrincipal, request: FleetHealthInput
    ) -> FleetHealthOut:
        _whole_fleet(caller)
        view = await self._health.summary(caller.workspace_id, request.days)
        return FleetHealthOut(
            machines=view.machines,
            scored=view.scored,
            average=view.average,
            grades=view.grades,
            categories=view.categories,
            worst=[
                WorstOut(machine_id=machine_id, name=safe(name), score=score)
                for machine_id, name, score in view.worst
            ],
            trend=[DayOut(day=item.day, score=item.score) for item in view.trend],
        )


class SearchInventoryInput(CapabilityModel):
    query: Annotated[str, Field(min_length=1, max_length=100)]
    kind: Literal["package", "python", "node", "container", "image"] | None = None


class VersionHoldersOut(CapabilityModel):
    version: str
    machines: int
    names: list[str]


class FoundOut(CapabilityModel):
    kind: str
    name: str
    versions: list[VersionHoldersOut]


class SearchInventoryOut(CapabilityModel):
    total: int
    found: list[FoundOut]


class SearchInventory(Capability[SearchInventoryInput, SearchInventoryOut]):
    name: ClassVar[str] = "search_inventory"
    summary: ClassVar[str] = (
        "Which machines have a package, library or container: matches by name across every "
        "machine's last deep scan, grouped by version with how many machines hold each."
    )
    risk: ClassVar[RiskClass] = RiskClass.READ
    input_model: ClassVar[type[CapabilityModel]] = SearchInventoryInput
    output_model: ClassVar[type[CapabilityModel]] = SearchInventoryOut

    def __init__(self, search: FleetSearch) -> None:
        self._search = search

    async def __call__(
        self, caller: OperatorPrincipal, request: SearchInventoryInput
    ) -> SearchInventoryOut:
        _whole_fleet(caller)
        groups, total = await self._search.find(
            caller.workspace_id, request.query, request.kind, None, 1
        )
        found: list[FoundOut] = []
        for group in groups[:MAX_GROUPS]:
            held: dict[str, set[str]] = {}
            for hit in group.hits:
                held.setdefault(safe(hit.version, 60), set()).add(safe(hit.machine_name))
            ranked = sorted(held.items(), key=lambda pair: (-len(pair[1]), pair[0]))
            found.append(
                FoundOut(
                    kind=group.kind,
                    name=safe(group.name),
                    versions=[
                        VersionHoldersOut(
                            version=version,
                            machines=len(names),
                            names=sorted(names)[:MAX_NAMES],
                        )
                        for version, names in ranked[:MAX_VERSIONS]
                    ],
                )
            )
        return SearchInventoryOut(total=total, found=found)


class ConsistencyInput(CapabilityModel):
    label: Annotated[str, Field(min_length=1, max_length=63)]
    value: Annotated[str, Field(min_length=1, max_length=63)] | None = None


class GroupOut(CapabilityModel):
    value: str
    machines: int


class DifferingOut(CapabilityModel):
    package: str
    majority: str | None
    off_majority: int
    versions: dict[str, str | None]


class ConsistencyOut(CapabilityModel):
    groups: list[GroupOut]
    compared: str | None
    machines: list[str]
    without_inventory: int
    differing: list[DifferingOut]


class GetFleetConsistency(Capability[ConsistencyInput, ConsistencyOut]):
    name: ClassVar[str] = "get_fleet_consistency"
    summary: ClassVar[str] = (
        "Which packages differ between machines that share a label, for example role=web: the "
        "version most machines hold, how many are off it, and each machine's version."
    )
    risk: ClassVar[RiskClass] = RiskClass.READ
    input_model: ClassVar[type[CapabilityModel]] = ConsistencyInput
    output_model: ClassVar[type[CapabilityModel]] = ConsistencyOut

    def __init__(self, compare: FleetConsistency) -> None:
        self._compare = compare

    async def __call__(
        self, caller: OperatorPrincipal, request: ConsistencyInput
    ) -> ConsistencyOut:
        _whole_fleet(caller)
        data, rows = await self._compare.compare_in(
            caller.workspace_id, request.label, request.value
        )
        names = {machine_id: safe(name) for machine_id, name in data.members}
        return ConsistencyOut(
            groups=[
                GroupOut(value=safe(item.value), machines=item.machines) for item in data.groups
            ],
            compared=None if data.value is None else safe(data.value),
            machines=sorted(names.values()),
            without_inventory=data.without_inventory,
            differing=[
                DifferingOut(
                    package=safe(row.name),
                    majority=None if row.majority is None else safe(row.majority, 60),
                    off_majority=row.off_majority,
                    versions={
                        names[machine_id]: None if version is None else safe(version, 60)
                        for machine_id, version in row.cells.items()
                        if machine_id in names
                    },
                )
                for row in rows[:MAX_ROWS]
            ],
        )
