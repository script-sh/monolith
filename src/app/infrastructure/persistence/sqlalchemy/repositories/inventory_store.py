from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import asdict
from typing import TYPE_CHECKING, Any, Final

from sqlalchemy import text

from src.app.domain.fleet.consistency import MAX_MACHINES, MAX_ROWS, ConsistencyData, GroupSize
from src.app.domain.fleet.inventory import (
    InventoryCounts,
    InventoryItem,
    InventoryRecord,
    InventoryStore,
    SearchGroup,
    SearchHit,
)
from src.app.domain.workspaces.value_objects import WorkspaceId

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.ext.asyncio import AsyncSession

_GET: Final = text(
    "SELECT workspace_id, inventory_hash, previous_hash, scanned_at, duration_ms, counts, errors, "
    "previous_scanned_at "
    "FROM machine_inventories WHERE machine_id = :machine"
)
_UPSERT: Final = text(
    """
INSERT INTO machine_inventories
  (machine_id, workspace_id, inventory_hash, previous_hash, scanned_at, duration_ms, counts, errors,
   previous_scanned_at)
VALUES (:machine, :workspace, :hash, :previous, :scanned_at, :duration, CAST(:counts AS jsonb),
        CAST(:errors AS jsonb), :previous_at)
ON CONFLICT (machine_id) DO UPDATE SET
  workspace_id = EXCLUDED.workspace_id, inventory_hash = EXCLUDED.inventory_hash,
  previous_hash = EXCLUDED.previous_hash, scanned_at = EXCLUDED.scanned_at,
  duration_ms = EXCLUDED.duration_ms, counts = EXCLUDED.counts, errors = EXCLUDED.errors,
  previous_scanned_at = EXCLUDED.previous_scanned_at
"""
)
_CLEAR: Final = text("DELETE FROM machine_inventory_items WHERE machine_id = :machine")
_ITEM: Final = text(
    "INSERT INTO machine_inventory_items (machine_id, workspace_id, kind, name, version, location, "
    "detail) VALUES (:machine, :workspace, :kind, :name, :version, :location, "
    "CAST(:detail AS jsonb)) ON CONFLICT DO NOTHING"
)
_GROUPS: Final = text(
    """
SELECT m.labels ->> :label AS value, count(*) AS machines
FROM machines m
JOIN machine_inventories v ON v.machine_id = m.id
WHERE m.workspace_id = :workspace AND m.revoked_at IS NULL AND m.labels ? :label
GROUP BY 1 ORDER BY 2 DESC, 1
"""
)
_MEMBERS: Final = text(
    """
SELECT m.id, m.name
FROM machines m
JOIN machine_inventories v ON v.machine_id = m.id
WHERE m.workspace_id = :workspace AND m.revoked_at IS NULL AND m.labels ->> :label = :value
ORDER BY m.name, m.id LIMIT :limit
"""
)
_WITHOUT: Final = text(
    """
SELECT count(*) FROM machines m
WHERE m.workspace_id = :workspace AND m.revoked_at IS NULL AND m.labels ->> :label = :value
  AND NOT EXISTS (SELECT 1 FROM machine_inventories v WHERE v.machine_id = m.id)
"""
)
_SPREAD: Final = text(
    """
WITH spread AS (
  SELECT name FROM machine_inventory_items
  WHERE kind = 'package' AND machine_id = ANY(:machines)
  GROUP BY name
  HAVING count(DISTINCT version) > 1 OR count(DISTINCT machine_id) < :size
  ORDER BY name LIMIT :limit
)
SELECT i.name, i.machine_id, i.version
FROM machine_inventory_items i JOIN spread s ON s.name = i.name
WHERE i.kind = 'package' AND i.machine_id = ANY(:machines)
"""
)
_SEARCH: Final = text(
    """
SELECT i.kind, i.name, i.version, i.location, i.detail, i.machine_id, m.name AS machine_name
FROM machine_inventory_items i
JOIN machines m ON m.id = i.machine_id AND m.revoked_at IS NULL
WHERE i.workspace_id = :workspace
  AND (CAST(:kind AS text) IS NULL OR i.kind = :kind)
  AND i.name ILIKE :pattern ESCAPE '\\'
ORDER BY i.kind, i.name, i.version, m.name
"""
)
_BATCH: Final = 1000


def _like(query: str) -> str:
    escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


class SqlAlchemyInventoryStore(InventoryStore):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, machine_id: uuid.UUID) -> InventoryRecord | None:
        row = (await self._session.execute(_GET, {"machine": machine_id})).first()
        if row is None:
            return None
        (
            workspace_id,
            inventory_hash,
            previous_hash,
            scanned_at,
            duration_ms,
            counts,
            errors,
            previous_scanned_at,
        ) = row
        return InventoryRecord(
            machine_id=machine_id,
            workspace_id=WorkspaceId(workspace_id),
            inventory_hash=inventory_hash,
            previous_hash=previous_hash,
            scanned_at=scanned_at,
            duration_ms=duration_ms,
            counts=InventoryCounts(**counts),
            errors=errors,
            previous_scanned_at=previous_scanned_at,
        )

    async def save(self, record: InventoryRecord) -> None:
        await self._session.execute(
            _UPSERT,
            {
                "machine": record.machine_id,
                "workspace": record.workspace_id.value,
                "hash": record.inventory_hash,
                "previous": record.previous_hash,
                "scanned_at": record.scanned_at,
                "duration": record.duration_ms,
                "counts": json.dumps(_counts(record.counts)),
                "errors": json.dumps(record.errors),
                "previous_at": record.previous_scanned_at,
            },
        )

    async def replace_items(
        self, machine_id: uuid.UUID, workspace_id: WorkspaceId, items: list[InventoryItem]
    ) -> None:
        await self._session.execute(_CLEAR, {"machine": machine_id})
        for start in range(0, len(items), _BATCH):
            await self._session.execute(
                _ITEM,
                [
                    {
                        "machine": machine_id,
                        "workspace": workspace_id.value,
                        "kind": item.kind,
                        "name": item.name,
                        "version": item.version,
                        "location": item.location,
                        "detail": json.dumps(item.detail),
                    }
                    for item in items[start : start + _BATCH]
                ],
            )

    async def consistency(
        self, workspace_id: WorkspaceId, label: str, value: str | None
    ) -> ConsistencyData:
        workspace = {"workspace": workspace_id.value, "label": label}
        groups = [
            GroupSize(found, int(count))
            for found, count in (await self._session.execute(_GROUPS, workspace)).all()
        ]
        chosen = value if value is not None else (groups[0].value if groups else None)
        if chosen is None or all(group.value != chosen for group in groups):
            return ConsistencyData(groups, None, [], 0, {}, more_rows=False)
        picked = {**workspace, "value": chosen}
        members = [
            (machine_id, name)
            for machine_id, name in (
                await self._session.execute(_MEMBERS, {**picked, "limit": MAX_MACHINES})
            ).all()
        ]
        without = int((await self._session.execute(_WITHOUT, picked)).scalar_one())
        cells: dict[str, dict[uuid.UUID, str]] = defaultdict(dict)
        more = False
        if len(members) > 1:
            found = (
                await self._session.execute(
                    _SPREAD,
                    {
                        "machines": [machine_id for machine_id, _ in members],
                        "size": len(members),
                        "limit": MAX_ROWS + 1,
                    },
                )
            ).all()
            for name, machine_id, version in found:
                cells[name][machine_id] = version
            more = len(cells) > MAX_ROWS
        return ConsistencyData(groups, chosen, members, without, dict(cells), more_rows=more)

    async def search(
        self,
        workspace_id: WorkspaceId,
        query: str,
        kind: str | None,
        version: tuple[str, str] | None,
        limit: int,
        offset: int,
    ) -> tuple[list[SearchGroup], int]:
        rows = (
            await self._session.execute(
                _SEARCH, {"workspace": workspace_id.value, "kind": kind, "pattern": _like(query)}
            )
        ).all()
        grouped: dict[tuple[str, str], list[SearchHit]] = defaultdict(list)
        for kind_, name, item_version, location, detail, machine_id, machine_name in rows:
            if version is not None and not _matches(item_version, *version):
                continue
            grouped[(kind_, name)].append(
                SearchHit(machine_id, machine_name, item_version, location, _detail(detail))
            )
        groups = [SearchGroup(kind_, name, hits) for (kind_, name), hits in grouped.items()]
        return groups[offset : offset + limit], len(groups)


def _counts(counts: InventoryCounts) -> dict[str, Any]:
    return asdict(counts)


def _detail(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _matches(candidate: str, operator: str, wanted: str) -> bool:
    if operator == "=":
        return candidate == wanted
    left, right = _key(candidate), _key(wanted)
    return {"<": left < right, "<=": left <= right, ">": left > right, ">=": left >= right}[
        operator
    ]


def _key(value: str) -> tuple[tuple[int, int | str], ...]:
    parts: list[tuple[int, int | str]] = []
    token = ""
    for char in value + "\0":
        if token and char.isdigit() != token[0].isdigit():
            parts.append((0, int(token)) if token[0].isdigit() else (1, token))
            token = ""
        if char.isalnum():
            token += char
        elif token:
            parts.append((0, int(token)) if token[0].isdigit() else (1, token))
            token = ""
    return tuple(parts)
