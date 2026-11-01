"""The fleet (`FLEET_SPEC.md`): enrolment, heartbeat, and what members see and change."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from src.app.application.common.policies.access_policy import Permission, assert_can
from src.app.domain.fleet.errors import (
    EnrolmentRefusedError,
    InvalidFactsError,
    MachineCredentialError,
    MachineLimitError,
    MachineNotFoundError,
)
from src.app.domain.fleet.facts import MAX_FACTS_BYTES, Facts
from src.app.domain.fleet.machine import (
    MAX_MACHINES,
    Machine,
    MachineListing,
    MachineQuery,
    labels_from,
    looks_like_a_machine_credential,
    machine_name,
    new_machine_credential,
)
from src.app.domain.users.entities.api_token import hash_secret
from src.app.domain.workspaces.machine_tokens import looks_like_a_machine_token

if TYPE_CHECKING:
    import uuid

    from src.app.application.common.policies.access_policy import Principal
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.application.playbooks.services.pull_throttle import HeartbeatThrottle
    from src.app.domain.fleet.machine import MachineRepository
    from src.app.domain.workspaces.machine_tokens import MachineTokenRepository
    from src.app.domain.workspaces.value_objects import WorkspaceId

MAX_AGENT_VERSION = 64


def facts_document(raw: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """E10: validated, bounded, and hashed canonically so an unchanged machine hashes alike."""
    if len(json.dumps(raw).encode()) > MAX_FACTS_BYTES:
        raise InvalidFactsError("Facts are larger than 2 MiB.")
    try:
        document = Facts.model_validate(raw).model_dump(mode="json", by_alias=True)
    except ValidationError as invalid:
        first = invalid.errors()[0]
        where = ".".join(str(part) for part in first["loc"])
        raise InvalidFactsError(f"facts.{where}: {first['msg']}") from invalid
    canonical = json.dumps(document, sort_keys=True, separators=(",", ":")).encode()
    return document, hashlib.sha256(canonical).hexdigest()


@dataclass(frozen=True, slots=True)
class Enrolled:
    machine_id: uuid.UUID
    credential: str


class EnrolMachine:
    def __init__(
        self,
        machines: MachineRepository,
        tokens: MachineTokenRepository,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._machines = machines
        self._tokens = tokens
        self._unit_of_work = unit_of_work

    async def execute(
        self,
        bearer: str | None,
        *,
        name: str,
        labels: list[str],
        facts: dict[str, Any] | None,
        agent_version: str | None,
    ) -> Enrolled:
        now = datetime.now(UTC)
        if bearer is None or not looks_like_a_machine_token(bearer):
            raise EnrolmentRefusedError
        token = await self._tokens.find(hash_secret(bearer))
        if token is None or token.id is None or not token.is_live(now):
            raise EnrolmentRefusedError
        document, digest = (None, None) if facts is None else facts_document(facts)
        if await self._machines.count_live(token.workspace_id) >= MAX_MACHINES:
            raise MachineLimitError(MAX_MACHINES)
        credential = new_machine_credential()
        machine = Machine(
            workspace_id=token.workspace_id,
            name=machine_name(name),
            labels=labels_from(labels),
            credential_hash=hash_secret(credential),
            credential_prefix=credential[:12],
            token_id=token.id,
            enrolled_at=now,
            last_seen_at=now,
            agent_version=None if agent_version is None else agent_version[:MAX_AGENT_VERSION],
            facts=document,
            facts_hash=digest,
            facts_at=None if document is None else now,
        )
        await self._machines.add(machine)
        await self._unit_of_work.commit()
        return Enrolled(machine.id, credential)


class Heartbeat:
    def __init__(
        self,
        machines: MachineRepository,
        tokens: MachineTokenRepository,
        throttle: HeartbeatThrottle,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._machines = machines
        self._tokens = tokens
        self._throttle = throttle
        self._unit_of_work = unit_of_work

    async def execute(
        self,
        bearer: str | None,
        *,
        client_ip: str | None,
        agent_version: str | None,
        facts: dict[str, Any] | None,
    ) -> None:
        machine = await live_machine(self._machines, self._tokens, bearer)
        await self._throttle.check(client_ip=str(machine.id))
        now = datetime.now(UTC)
        machine.last_seen_at = now
        machine.last_address = client_ip
        if agent_version is not None:
            machine.agent_version = agent_version[:MAX_AGENT_VERSION]
        if facts is not None:
            machine.facts, machine.facts_hash = facts_document(facts)
            machine.facts_at = now
        await self._machines.save(machine)
        await self._unit_of_work.commit()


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


class Fleet:
    """What members read and change: view to read, manage to change (E8)."""

    def __init__(self, machines: MachineRepository, unit_of_work: UnitOfWork) -> None:
        self._machines = machines
        self._unit_of_work = unit_of_work

    async def browse(
        self, actor: Principal, workspace_id: WorkspaceId, query: MachineQuery
    ) -> tuple[list[MachineListing], int]:
        assert_can(actor, workspace_id, Permission.VIEW)
        return await self._machines.browse(workspace_id, query, datetime.now(UTC))

    async def get(self, actor: Principal, machine_id: uuid.UUID) -> MachineListing:
        found = await self._machines.get(machine_id)
        if found is None:
            raise MachineNotFoundError
        assert_can(actor, found.machine.workspace_id, Permission.VIEW)
        return found

    async def update(
        self,
        actor: Principal,
        machine_id: uuid.UUID,
        *,
        name: str | None,
        labels: list[str] | None,
    ) -> MachineListing:
        found = await self.get(actor, machine_id)
        assert_can(actor, found.machine.workspace_id, Permission.MANAGE)
        if name is not None:
            found.machine.name = machine_name(name)
        if labels is not None:
            found.machine.labels = labels_from(labels)
        await self._machines.save(found.machine)
        await self._unit_of_work.commit()
        return found

    async def revoke(self, actor: Principal, machine_id: uuid.UUID) -> None:
        found = await self.get(actor, machine_id)
        assert_can(actor, found.machine.workspace_id, Permission.MANAGE)
        if found.machine.revoked_at is None:
            found.machine.revoked_at = datetime.now(UTC)
            await self._machines.save(found.machine)
            await self._unit_of_work.commit()
