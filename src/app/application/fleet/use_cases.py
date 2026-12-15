"""The fleet (`FLEET_SPEC.md`): enrolment, heartbeat, and what members see and change."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from src.app.application.common.policies.access_policy import Permission, assert_can
from src.app.application.fleet.metrics import record_metrics
from src.app.domain.fleet.errors import (
    EnrolmentRefusedError,
    InvalidFactsError,
    MachineCredentialError,
    MachineLimitError,
    MachineNotFoundError,
)
from src.app.domain.fleet.facts import (
    MAX_FACTS_BYTES,
    Facts,
    canonical_bytes,
    dumped,
    stable_part,
    volatile_part,
)
from src.app.domain.fleet.machine import (
    AGENT_CAPABILITIES,
    FACTS_SCHEMA_ADVERTISED,
    MACHINE_PLAYBOOKS_WINDOW,
    MAX_MACHINES,
    Machine,
    MachineDetail,
    MachineListing,
    MachineQuery,
    labels_from,
    looks_like_a_machine_credential,
    machine_name,
    new_machine_credential,
)
from src.app.domain.fleet.metrics import LIVE_INTERVAL_SECONDS
from src.app.domain.users.entities.api_token import hash_secret
from src.app.domain.workspaces.machine_tokens import looks_like_a_machine_token

if TYPE_CHECKING:
    import uuid
    from collections.abc import Sequence

    from src.app.application.common.policies.access_policy import Principal
    from src.app.application.common.ports.blob_store import BlobStore
    from src.app.application.common.ports.live_samples import LiveSamples
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.application.fleet.enrol_throttle import EnrolThrottle
    from src.app.application.playbooks.services.pull_throttle import HeartbeatThrottle
    from src.app.domain.fleet.machine import MachinePlaybooks, MachineRepository
    from src.app.domain.fleet.metrics import MetricsStore
    from src.app.domain.machine_jobs.job import JobRepository
    from src.app.domain.workspaces.machine_tokens import MachineTokenRepository
    from src.app.domain.workspaces.value_objects import WorkspaceId

MAX_AGENT_VERSION = 64


@dataclass(frozen=True, slots=True)
class FactsDocument:
    document: dict[str, Any]
    stable: bytes
    digest: str
    volatile: dict[str, Any]

    def record_on(self, machine: Machine, at: datetime) -> None:
        os = self.document["os"]
        machine.facts_hash = self.digest
        machine.facts_volatile = self.volatile
        machine.facts_hostname = self.document["hostname"]
        machine.facts_os_id = os["id"]
        machine.facts_os_version_id = os["version_id"]
        machine.facts_arch = self.document["arch"]
        machine.facts_at = at


def facts_document(raw: dict[str, Any]) -> FactsDocument:
    """E10: validated and bounded; BS8: the stable part is the blob, hashed canonically."""
    if len(json.dumps(raw).encode()) > MAX_FACTS_BYTES:
        raise InvalidFactsError("Facts are larger than 2 MiB.")
    try:
        document = dumped(Facts.model_validate(raw))
    except ValidationError as invalid:
        first = invalid.errors()[0]
        where = ".".join(str(part) for part in first["loc"])
        raise InvalidFactsError(f"facts.{where}: {first['msg']}") from invalid
    stable = canonical_bytes(stable_part(document))
    return FactsDocument(
        document=document,
        stable=stable,
        digest=hashlib.sha256(stable).hexdigest(),
        volatile=volatile_part(document),
    )


async def store_facts(
    blobs: BlobStore, machine: Machine, raw: dict[str, Any], at: datetime
) -> FactsDocument:
    facts = facts_document(raw)
    if facts.digest != machine.facts_hash:
        await blobs.put(facts.stable)
    facts.record_on(machine, at)
    return facts


@dataclass(frozen=True, slots=True)
class Enrolled:
    machine_id: uuid.UUID
    credential: str
    labels: dict[str, str]


class EnrolMachine:
    def __init__(
        self,
        machines: MachineRepository,
        tokens: MachineTokenRepository,
        blobs: BlobStore,
        unit_of_work: UnitOfWork,
        throttle: EnrolThrottle,
    ) -> None:
        self._machines = machines
        self._tokens = tokens
        self._blobs = blobs
        self._unit_of_work = unit_of_work
        self._throttle = throttle

    async def execute(
        self,
        bearer: str | None,
        *,
        name: str,
        labels: list[str],
        facts: dict[str, Any] | None,
        agent_version: str | None,
        client_ip: str | None = None,
    ) -> Enrolled:
        """Labels the machine sends are kept only when its token allows it (T6); otherwise it
        enrols with none and an admin labels it."""
        now = datetime.now(UTC)
        await self._throttle.check_address(client_ip)
        if bearer is None or not looks_like_a_machine_token(bearer):
            raise EnrolmentRefusedError
        token = await self._tokens.find(hash_secret(bearer))
        if token is None or token.id is None or not token.is_live(now):
            raise EnrolmentRefusedError
        await self._throttle.check_token(token.id)
        chosen = labels_from(labels)
        checked = None if facts is None else facts_document(facts)
        if await self._machines.count_live(token.workspace_id) >= MAX_MACHINES:
            raise MachineLimitError(MAX_MACHINES)
        if not await self._tokens.spend_enrolment(token.id):
            raise EnrolmentRefusedError
        credential = new_machine_credential()
        machine = Machine(
            workspace_id=token.workspace_id,
            name=machine_name(name),
            labels=chosen if token.agent_labels else {},
            credential_hash=hash_secret(credential),
            credential_prefix=credential[:12],
            token_id=token.id,
            enrolled_at=now,
            last_seen_at=now,
            agent_version=None if agent_version is None else agent_version[:MAX_AGENT_VERSION],
        )
        if checked is not None:
            await self._blobs.put(checked.stable)
            checked.record_on(machine, now)
        await self._machines.add(machine)
        await self._unit_of_work.commit()
        return Enrolled(machine.id, credential, dict(machine.labels))


@dataclass(frozen=True, slots=True)
class AgentReport:
    """What a protocol 2 agent says about itself on every beat (`MACHINE_INSIGHT_PLAN` 2.0-2.1)."""

    protocol: int = 1
    heartbeat_seconds: int | None = None
    boot_id: str | None = None
    boot_time: datetime | None = None
    capabilities: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class HeartbeatAnswer:
    facts_schema: int
    scan: bool
    live_until: datetime | None
    live_interval_seconds: int | None


class Heartbeat:
    def __init__(
        self,
        machines: MachineRepository,
        tokens: MachineTokenRepository,
        throttle: HeartbeatThrottle,
        blobs: BlobStore,
        unit_of_work: UnitOfWork,
        metrics: MetricsStore,
        samples: LiveSamples,
    ) -> None:
        self._machines = machines
        self._tokens = tokens
        self._throttle = throttle
        self._blobs = blobs
        self._unit_of_work = unit_of_work
        self._metrics = metrics
        self._samples = samples

    async def execute(
        self,
        bearer: str | None,
        *,
        client_ip: str | None,
        agent_version: str | None,
        facts: dict[str, Any] | None,
        report: AgentReport = AgentReport(),
        metrics: dict[str, Any] | None = None,
    ) -> HeartbeatAnswer | None:
        machine = await live_machine(self._machines, self._tokens, bearer)
        await self._throttle.check(client_ip=str(machine.id))
        now = datetime.now(UTC)
        machine.last_seen_at = now
        machine.last_address = client_ip
        if agent_version is not None:
            machine.agent_version = agent_version[:MAX_AGENT_VERSION]
        machine.agent_protocol = report.protocol
        machine.heartbeat_seconds = report.heartbeat_seconds
        machine.agent_capabilities = tuple(sorted(AGENT_CAPABILITIES & set(report.capabilities)))
        machine.boot_id = report.boot_id
        machine.boot_time = report.boot_time
        scan_requested = machine.inventory_requested_at is not None
        machine.inventory_requested_at = None
        if facts is not None:
            await store_facts(self._blobs, machine, facts, now)
        await self._machines.save(machine)
        await record_metrics(self._metrics, machine, metrics, now)
        await self._unit_of_work.commit()
        if report.protocol < 2:
            return None
        live_until = await self._samples.until(machine.id, now)
        return HeartbeatAnswer(
            facts_schema=FACTS_SCHEMA_ADVERTISED,
            scan=scan_requested,
            live_until=live_until,
            live_interval_seconds=LIVE_INTERVAL_SECONDS if live_until is not None else None,
        )


async def live_machine(
    machines: MachineRepository, tokens: MachineTokenRepository, bearer: str | None
) -> Machine:
    """E4: a revoked machine, or one whose enrolling token stopped working, is no machine."""
    if bearer is None or not looks_like_a_machine_credential(bearer):
        raise MachineCredentialError
    machine = await machines.by_credential(hash_secret(bearer))
    if machine is None or machine.revoked_at is not None or machine.token_id is None:
        raise MachineCredentialError
    token = await tokens.get(machine.token_id)
    if token is None or not token.is_live(datetime.now(UTC)):
        raise MachineCredentialError
    return machine


async def with_playbooks(
    playbooks: MachinePlaybooks,
    workspace_id: WorkspaceId,
    items: Sequence[MachineListing],
    now: datetime,
) -> list[MachineListing]:
    found = await playbooks.of(
        workspace_id, [item.machine.id for item in items], now - MACHINE_PLAYBOOKS_WINDOW
    )
    return [replace(item, playbooks=found.get(item.machine.id, ())) for item in items]


class Fleet:
    """What members read and change: view to read, manage to change (E8)."""

    def __init__(
        self,
        machines: MachineRepository,
        jobs: JobRepository,
        playbooks: MachinePlaybooks,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._machines = machines
        self._jobs = jobs
        self._playbooks = playbooks
        self._unit_of_work = unit_of_work

    async def browse(
        self, actor: Principal, workspace_id: WorkspaceId, query: MachineQuery
    ) -> tuple[list[MachineListing], int]:
        assert_can(actor, workspace_id, Permission.VIEW)
        now = datetime.now(UTC)
        items, total = await self._machines.browse(workspace_id, query, now)
        return await with_playbooks(self._playbooks, workspace_id, items, now), total

    async def get(self, actor: Principal, machine_id: uuid.UUID) -> MachineDetail:
        found = await self._find(actor, machine_id)
        [listing] = await with_playbooks(
            self._playbooks, found.machine.workspace_id, [found], datetime.now(UTC)
        )
        return await self._detail(listing)

    async def update(
        self,
        actor: Principal,
        machine_id: uuid.UUID,
        *,
        name: str | None,
        labels: list[str] | None,
    ) -> MachineDetail:
        found = await self._find(actor, machine_id)
        assert_can(actor, found.machine.workspace_id, Permission.MANAGE)
        if name is not None:
            found.machine.name = machine_name(name)
        if labels is not None:
            found.machine.labels = labels_from(labels)
        await self._machines.save(found.machine)
        await self._unit_of_work.commit()
        return await self._detail(found)

    async def revoke(self, actor: Principal, machine_id: uuid.UUID) -> None:
        found = await self._find(actor, machine_id)
        assert_can(actor, found.machine.workspace_id, Permission.MANAGE)
        if found.machine.revoked_at is None:
            found.machine.revoked_at = datetime.now(UTC)
            await self._machines.save(found.machine)
            await self._jobs.close_for_machines([found.machine.id])
            await self._unit_of_work.commit()

    async def _find(self, actor: Principal, machine_id: uuid.UUID) -> MachineListing:
        found = await self._machines.get(machine_id)
        if found is None:
            raise MachineNotFoundError
        assert_can(actor, found.machine.workspace_id, Permission.VIEW)
        return found

    async def _detail(self, listing: MachineListing) -> MachineDetail:
        return MachineDetail(listing, await self._machines.facts_of(listing.machine))
