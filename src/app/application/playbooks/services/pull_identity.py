"""Who a pull or a run report says it is, as far as `/pull` cares (`WORKSPACES_SPEC.md` K8,
`MACHINES_SPEC.md` M4, M10, M12)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from src.app.application.common.policies.access_policy import Permission, allows
from src.app.domain.fleet.machine import looks_like_a_machine_credential
from src.app.domain.playbooks.value_objects.origin import Origin
from src.app.domain.users.entities.api_token import hash_secret, looks_like_a_token
from src.app.domain.workspaces.machine_tokens import looks_like_a_machine_token

if TYPE_CHECKING:
    from src.app.domain.fleet.machine import MachineRepository
    from src.app.domain.playbooks.entities.playbook import Playbook
    from src.app.domain.users.repositories.api_token_repository import ApiTokenRepository
    from src.app.domain.workspaces.machine_tokens import MachineTokenRepository
    from src.app.domain.workspaces.repositories import WorkspaceRepository
    from src.app.domain.workspaces.value_objects import Role


@dataclass(frozen=True, slots=True)
class PresentedToken:
    """`token_hash` is set for any live token that belongs to somebody, member or not, so its
    last use can be stamped. `role` is the owner's role in the playbook's workspace;
    `machine` says a machine token of that workspace covers this playbook. `origin` is what the
    audit records: a token that granted nothing is recorded as nobody (M12)."""

    origin: Origin
    token_hash: str | None = None
    role: Role | None = None
    machine: bool = False


class PullIdentity:
    def __init__(
        self,
        tokens: ApiTokenRepository,
        machine_tokens: MachineTokenRepository,
        workspaces: WorkspaceRepository,
        machines: MachineRepository,
    ) -> None:
        self._tokens = tokens
        self._machine_tokens = machine_tokens
        self._workspaces = workspaces
        self._machines = machines

    async def resolve(
        self, bearer: str | None, playbook: Playbook, client_ip: str | None
    ) -> PresentedToken:
        """Read on every request and never cached (W11): a member removed a moment ago, or a
        token revoked a moment ago, is a stranger on the very next pull. Anything that is not a
        live token is no token at all."""
        nobody = Origin.anonymous(client_ip, public=playbook.is_public)
        if bearer is None:
            return PresentedToken(origin=nobody)
        if looks_like_a_machine_token(bearer):
            return await self._machine(bearer, playbook, client_ip, nobody)
        if looks_like_a_machine_credential(bearer):
            return await self._host(bearer, playbook, client_ip, nobody)
        if not looks_like_a_token(bearer):
            return PresentedToken(origin=nobody)

        token_hash = hash_secret(bearer)
        token = await self._tokens.find_active(token_hash)
        if token is None or token.id is None:
            return PresentedToken(origin=nobody)
        role = await self._workspaces.role_of(playbook.workspace_id, token.user_id)
        origin = (
            Origin.member(client_ip, token.user_id, token.id)
            if allows(role, Permission.VIEW)
            else nobody
        )
        return PresentedToken(origin=origin, token_hash=token_hash, role=role)

    async def _host(
        self, bearer: str, playbook: Playbook, client_ip: str | None, nobody: Origin
    ) -> PresentedToken:
        """`FLEET_SPEC.md` E3-E4: an enrolled server pulls with its own credential, as the token
        it enrolled with - that token's scope, read now, so revoking either closes the door."""
        machine = await self._machines.by_credential(hash_secret(bearer))
        if machine is None or machine.revoked_at is not None or machine.token_id is None:
            return PresentedToken(origin=nobody)
        token = await self._machine_tokens.get(machine.token_id)
        if (
            token is None
            or token.id is None
            or not token.opens(playbook.workspace_id, playbook.id, datetime.now(UTC))
        ):
            return PresentedToken(origin=nobody)
        return PresentedToken(
            origin=Origin.machine(client_ip, token.id, str(machine.id)), machine=True
        )

    async def _machine(
        self, bearer: str, playbook: Playbook, client_ip: str | None, nobody: Origin
    ) -> PresentedToken:
        token_hash = hash_secret(bearer)
        token = await self._machine_tokens.find(token_hash)
        if (
            token is None
            or token.id is None
            or not token.opens(playbook.workspace_id, playbook.id, datetime.now(UTC))
        ):
            return PresentedToken(origin=nobody)
        return PresentedToken(
            origin=Origin.machine(client_ip, token.id), token_hash=token_hash, machine=True
        )
