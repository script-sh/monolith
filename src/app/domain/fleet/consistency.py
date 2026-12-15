"""Do the machines of one role carry the same packages (`MACHINE_INSIGHT_PLAN` 13)?

Within a group, a package is *inconsistent* when its version differs between machines or some
machine lacks it. The majority version is what most machines hold; a machine off it is the one
to look at.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    import uuid

MAX_MACHINES: Final = 40
MAX_ROWS: Final = 100


@dataclass(frozen=True, slots=True)
class GroupSize:
    value: str
    machines: int


@dataclass(frozen=True, slots=True)
class ConsistencyData:
    groups: list[GroupSize]
    value: str | None
    members: list[tuple[uuid.UUID, str]]
    without_inventory: int
    cells: dict[str, dict[uuid.UUID, str]]
    more_rows: bool = False


@dataclass(frozen=True, slots=True)
class ConsistencyRow:
    name: str
    majority: str | None
    cells: dict[uuid.UUID, str | None]
    off_majority: int


def majority_version(versions: list[str]) -> str | None:
    if not versions:
        return None
    counts = Counter(versions)
    best = max(counts.values())
    return sorted(version for version, count in counts.items() if count == best)[0]


def rows_of(
    members: list[tuple[uuid.UUID, str]], cells: dict[str, dict[uuid.UUID, str]]
) -> list[ConsistencyRow]:
    rows: list[ConsistencyRow] = []
    for name, held in cells.items():
        full = {machine_id: held.get(machine_id) for machine_id, _ in members}
        if len(set(full.values())) < 2:
            continue
        majority = majority_version([version for version in full.values() if version is not None])
        off = sum(1 for version in full.values() if version != majority)
        rows.append(ConsistencyRow(name, majority, full, off))
    return sorted(rows, key=lambda row: (-row.off_majority, row.name))[:MAX_ROWS]
