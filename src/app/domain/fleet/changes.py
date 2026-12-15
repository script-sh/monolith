"""What changed on a machine between two inventory snapshots, and who changed it
(`MACHINE_INSIGHT_PLAN` 9.1-9.2). Pure and deterministic."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Final

if TYPE_CHECKING:
    import uuid
    from collections.abc import Sequence
    from datetime import date, datetime

    from src.app.domain.fleet.inventory import InventoryDocument

BULK_ABOVE: Final = 200
BULK_SUBJECTS: Final = 20
INDIRECT_WINDOW: Final = timedelta(minutes=15)
RETENTION: Final = timedelta(days=365)

PACKAGE_KINDS: Final = frozenset({"package_installed", "package_removed", "package_upgraded"})


class Attribution(StrEnum):
    MANAGED = "managed"
    MANAGED_INDIRECT = "managed_indirect"
    UNMANAGED = "unmanaged"


@dataclass(frozen=True, slots=True)
class Change:
    kind: str
    subject: str
    before: dict[str, Any] | None = None
    after: dict[str, Any] | None = None
    severity: str = "info"


@dataclass(frozen=True, slots=True)
class JobWindow:
    job_id: uuid.UUID
    version_id: uuid.UUID
    started_at: datetime
    finished_at: datetime | None
    approved_by: int | None
    packages: frozenset[str] = field(default_factory=frozenset)


@dataclass(frozen=True, slots=True)
class Attributed:
    change: Change
    attribution: Attribution
    job_id: uuid.UUID | None = None
    version_id: uuid.UUID | None = None
    approved_by: int | None = None


@dataclass(frozen=True, slots=True)
class StoredChange:
    id: int
    machine_id: uuid.UUID
    at: datetime
    since: datetime | None
    kind: str
    subject: str
    before: dict[str, Any] | None
    after: dict[str, Any] | None
    attribution: str
    job_id: uuid.UUID | None
    version_id: uuid.UUID | None
    approved_by: int | None
    severity: str


@dataclass(frozen=True, slots=True)
class DayCount:
    day: date
    managed: int
    unmanaged: int


def _versions(document: InventoryDocument) -> dict[str, dict[str, str]]:
    sections = document.sections
    found: dict[str, dict[str, str]] = {"package": {}, "python": {}, "node": {}}
    if sections.packages is not None:
        found["package"] = {n: d.version for n, d in sections.packages.packages.items()}
    if sections.python is not None:
        found["python"] = {i.name: i.version for i in sections.python.items}
    if sections.node is not None:
        found["node"] = {i.name: i.version for i in sections.node.items}
    return found


def _present(document: InventoryDocument) -> frozenset[str]:
    sections = document.sections
    return frozenset(
        name
        for name in ("packages", "kernels", "python", "node", "containers")
        if getattr(sections, name) is not None
    )


def _compare(kind: str, before: dict[str, str], after: dict[str, str]) -> list[Change]:
    found: list[Change] = []
    for name in sorted(after.keys() - before.keys()):
        found.append(Change(f"{kind}_installed", name, None, {"version": after[name]}))
    for name in sorted(before.keys() - after.keys()):
        found.append(Change(f"{kind}_removed", name, {"version": before[name]}, None))
    for name in sorted(before.keys() & after.keys()):
        if before[name] != after[name]:
            found.append(
                Change(
                    f"{kind}_upgraded",
                    name,
                    {"version": before[name]},
                    {"version": after[name]},
                )
            )
    return found


def _containers(document: InventoryDocument) -> dict[str, str]:
    section = document.sections.containers
    return {} if section is None else {i.name: i.image for i in section.items}


def _bulk(found: list[Change]) -> list[Change]:
    by_kind: dict[str, list[Change]] = {}
    for change in found:
        by_kind.setdefault(change.kind, []).append(change)
    out: list[Change] = []
    for kind in sorted(by_kind):
        group = by_kind[kind]
        if len(group) <= BULK_ABOVE:
            out.extend(group)
            continue
        out.append(
            Change(
                "bulk",
                kind,
                None,
                {"count": len(group), "subjects": [c.subject for c in group[:BULK_SUBJECTS]]},
            )
        )
    return out


def diff(previous: InventoryDocument | None, current: InventoryDocument) -> list[Change]:
    if previous is None:
        return []
    old, new = _present(previous), _present(current)
    found: list[Change] = []
    extended = sorted(new - old)
    if extended:
        found.append(Change("inventory_extended", ",".join(extended), None, {"sections": extended}))
    before, after = _versions(previous), _versions(current)
    for kind, section in (("package", "packages"), ("python", "python"), ("node", "node")):
        if section in old & new:
            found.extend(_compare(kind, before[kind], after[kind]))
    if "kernels" in old & new:
        was, now = previous.sections.kernels, current.sections.kernels
        if was is not None and now is not None and was.running != now.running:
            found.append(
                Change(
                    "kernel_changed",
                    now.running,
                    {"running": was.running},
                    {"running": now.running},
                )
            )
    if "containers" in old & new:
        was_c, now_c = _containers(previous), _containers(current)
        for name in sorted(now_c.keys() - was_c.keys()):
            found.append(Change("container_added", name, None, {"image": now_c[name]}))
        for name in sorted(was_c.keys() - now_c.keys()):
            found.append(Change("container_removed", name, {"image": was_c[name]}, None))
        for name in sorted(was_c.keys() & now_c.keys()):
            if was_c[name] != now_c[name]:
                found.append(
                    Change(
                        "container_updated", name, {"image": was_c[name]}, {"image": now_c[name]}
                    )
                )
    return _bulk(found)


def _overlaps(window: JobWindow, since: datetime, at: datetime) -> bool:
    return window.started_at <= at and (window.finished_at is None or window.finished_at >= since)


def attribute(
    changes: Sequence[Change], at: datetime, since: datetime | None, windows: Sequence[JobWindow]
) -> list[Attributed]:
    start = since if since is not None else at - INDIRECT_WINDOW
    overlapping = sorted(
        (w for w in windows if _overlaps(w, start, at)), key=lambda w: w.started_at
    )
    recent = [
        w for w in overlapping if w.finished_at is None or w.finished_at >= at - INDIRECT_WINDOW
    ]
    out: list[Attributed] = []
    for change in changes:
        named = [w for w in overlapping if change.subject in w.packages]
        if change.kind in PACKAGE_KINDS and named:
            window = named[-1]
            out.append(
                Attributed(
                    change,
                    Attribution.MANAGED,
                    window.job_id,
                    window.version_id,
                    window.approved_by,
                )
            )
        elif change.kind != "inventory_extended" and recent:
            window = recent[-1]
            out.append(
                Attributed(
                    change,
                    Attribution.MANAGED_INDIRECT,
                    window.job_id,
                    window.version_id,
                    window.approved_by,
                )
            )
        else:
            out.append(Attributed(change, Attribution.UNMANAGED))
    return out


class ChangeStore(ABC):
    @abstractmethod
    async def job_windows(
        self, machine_id: uuid.UUID, since: datetime, at: datetime
    ) -> list[JobWindow]: ...

    @abstractmethod
    async def record(
        self,
        machine_id: uuid.UUID,
        workspace_id: uuid.UUID,
        inventory_hash: str,
        at: datetime,
        since: datetime | None,
        found: Sequence[Attributed],
    ) -> None: ...

    @abstractmethod
    async def prune(self, machine_id: uuid.UUID, cutoff: datetime) -> None: ...

    @abstractmethod
    async def of_machine(
        self,
        machine_id: uuid.UUID,
        *,
        since: datetime | None,
        kinds: Sequence[str],
        attribution: str | None,
        before_id: int | None,
        limit: int,
    ) -> list[StoredChange]: ...

    @abstractmethod
    async def of_workspace(
        self,
        workspace_id: uuid.UUID,
        *,
        since: datetime | None,
        kinds: Sequence[str],
        attribution: str | None,
        before_id: int | None,
        limit: int,
    ) -> list[StoredChange]: ...

    @abstractmethod
    async def calendar(self, workspace_id: uuid.UUID, days: int, today: date) -> list[DayCount]: ...
