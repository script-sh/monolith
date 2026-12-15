"""The service map: read what the machines last said about their sockets, and ask them again
(`MACHINE_INSIGHT_PLAN` 13)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Final

from src.app.application.common.policies.access_policy import Permission, assert_can
from src.app.application.machine_jobs.use_cases import Target
from src.app.domain.fleet.machine import online_window
from src.app.domain.fleet.topology import Observation, PeerCount, Topology, build
from src.app.domain.machine_jobs.job import JobKind

if TYPE_CHECKING:
    import uuid

    from src.app.application.common.policies.access_policy import Principal
    from src.app.application.common.ports.blob_store import BlobStore
    from src.app.application.fleet.health import FleetHealth
    from src.app.application.machine_jobs.inspections import InspectionThrottle
    from src.app.application.machine_jobs.machine_tasks import DispatchMachineTask
    from src.app.domain.machine_jobs.job import JobRepository
    from src.app.domain.workspaces.value_objects import WorkspaceId

INSPECTION: Final = "connections"
MAX_PEERS: Final = 200
MAX_ADDRESSES: Final = 16


@dataclass(frozen=True, slots=True)
class MachineNode:
    machine_id: uuid.UUID
    name: str
    online: bool
    score: int | None
    grade: str
    labels: dict[str, str]
    observed_at: datetime | None


@dataclass(frozen=True, slots=True)
class TopologyView:
    topology: Topology
    machines: dict[uuid.UUID, MachineNode]
    observed: int
    total: int


def _peers(items: Any) -> tuple[PeerCount, ...]:
    found: list[PeerCount] = []
    for item in items if isinstance(items, list) else []:
        if (
            isinstance(item, dict)
            and isinstance(item.get("peer"), str)
            and isinstance(item.get("port"), int)
            and isinstance(item.get("count"), int)
            and 0 < item["port"] < 65536
            and item["count"] > 0
        ):
            found.append(PeerCount(item["peer"][:64], item["port"], item["count"]))
    return tuple(found[:MAX_PEERS])


def parse(machine_id: uuid.UUID, document: Any) -> Observation | None:
    if not isinstance(document, dict):
        return None
    own = document.get("addresses")
    addresses = (
        tuple(a[:64] for a in own if isinstance(a, str))[:MAX_ADDRESSES]
        if isinstance(own, list)
        else ()
    )
    return Observation(
        machine_id, addresses, _peers(document.get("outgoing")), _peers(document.get("incoming"))
    )


class FleetTopology:
    def __init__(self, jobs: JobRepository, blobs: BlobStore, health: FleetHealth) -> None:
        self._jobs = jobs
        self._blobs = blobs
        self._health = health

    async def of(self, actor: Principal, workspace_id: WorkspaceId) -> TopologyView:
        assert_can(actor, workspace_id, Permission.VIEW)
        now = datetime.now(UTC)
        views = await self._health.machines(workspace_id)
        finished = {
            item.machine_id: item
            for item in await self._jobs.latest_inspections(workspace_id, INSPECTION)
        }
        observations: list[Observation] = []
        for machine_id, item in finished.items():
            data = await self._blobs.get(item.result_hash)
            if data is None:
                continue
            try:
                parsed = parse(machine_id, json.loads(data))
            except ValueError:
                continue
            if parsed is not None:
                observations.append(parsed)
        seen = {item.machine_id for item in observations}
        machines = {
            machine.id: MachineNode(
                machine_id=machine.id,
                name=machine.name,
                online=machine.last_seen_at is not None
                and now - machine.last_seen_at <= online_window(machine.heartbeat_seconds),
                score=view.health.score,
                grade=view.health.grade,
                labels=dict(machine.labels),
                observed_at=finished[machine.id].finished_at if machine.id in seen else None,
            )
            for machine, view in views
        }
        topology = build([(m.machine_id, m.name) for m in machines.values()], observations)
        return TopologyView(topology, machines, len(seen & set(machines)), len(machines))


class RefreshTopology:
    def __init__(self, dispatch: DispatchMachineTask, throttle: InspectionThrottle) -> None:
        self._dispatch = dispatch
        self._throttle = throttle

    async def execute(self, actor: Principal, workspace_id: WorkspaceId) -> int:
        assert_can(actor, workspace_id, Permission.EDIT)
        await self._throttle.check(client_ip=str(actor.user_id.value))
        dispatched = await self._dispatch.execute(
            actor, workspace_id, JobKind.INSPECT, {"inspection": INSPECTION}, Target.of(None, "")
        )
        return len(dispatched.jobs)
