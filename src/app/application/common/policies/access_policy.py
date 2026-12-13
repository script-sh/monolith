"""The single place every access decision goes through.

Two questions live here, and deliberately not in a handler: may this actor do this in a
workspace, and may this request pull this playbook. Tenancy arrived as a change to these
functions (`WORKSPACES_SPEC.md` K5) rather than as checks scattered across routers.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Final, Protocol, runtime_checkable

from src.app.core.errors.base import ForbiddenError, NotFoundError
from src.app.domain.assistant.mode import ChatMode
from src.app.domain.operators.errors import OperatorRefusedError
from src.app.domain.playbooks.value_objects.ip_rule import ip_denied, ip_rules_allow
from src.app.domain.workspaces.organizations import OrgRole
from src.app.domain.workspaces.value_objects import Role

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from datetime import datetime
    from uuid import UUID

    from src.app.domain.operators.operator import RiskClass
    from src.app.domain.playbooks.value_objects.ip_rule import NetworkRule
    from src.app.domain.users.value_objects.user_id import UserId
    from src.app.domain.workspaces.organizations import OrganizationId
    from src.app.domain.workspaces.value_objects import WorkspaceId


class Permission(StrEnum):
    VIEW = "view"
    EDIT = "edit"
    MANAGE = "manage"
    OWN = "own"


_LEAST_ROLE: Final = {
    Permission.VIEW: Role.VIEWER,
    Permission.EDIT: Role.EDITOR,
    Permission.MANAGE: Role.ADMIN,
    Permission.OWN: Role.OWNER,
}


@dataclass(frozen=True, slots=True)
class Principal:
    """The caller and its role in every live workspace it belongs to, read from the database
    once per request - never from the token, so a removed member loses access on the next
    request (K5)."""

    user_id: UserId
    personal_workspace_id: WorkspaceId
    # Team and personal roles only. An organisation role is never in here (D3).
    roles: Mapping[WorkspaceId, Role]
    organizations: Mapping[OrganizationId, OrgRole] = field(default_factory=dict)

    def role_in(self, workspace_id: WorkspaceId) -> Role | None:
        return self.roles.get(workspace_id)

    def org_role_in(self, organization_id: OrganizationId) -> OrgRole | None:
        return self.organizations.get(organization_id)


def allows(role: Role | None, permission: Permission) -> bool:
    return role is not None and role.at_least(_LEAST_ROLE[permission])


def can(actor: Principal, workspace_id: WorkspaceId, permission: Permission) -> bool:
    if not isinstance(actor, Principal):
        return False
    return allows(actor.role_in(workspace_id), permission)


def assert_can(actor: Principal, workspace_id: WorkspaceId, permission: Permission) -> None:
    if not can(actor, workspace_id, permission):
        raise ForbiddenError("You do not have access to this resource.")


class OrgPermission(StrEnum):
    VIEW = "view"
    MANAGE = "manage"
    OWN = "own"


_LEAST_ORG_ROLE: Final = {
    OrgPermission.VIEW: OrgRole.MEMBER,
    OrgPermission.MANAGE: OrgRole.ADMIN,
    OrgPermission.OWN: OrgRole.OWNER,
}


def org_allows(role: OrgRole | None, permission: OrgPermission) -> bool:
    return role is not None and role.at_least(_LEAST_ORG_ROLE[permission])


def can_in_organization(
    actor: Principal, organization_id: OrganizationId, permission: OrgPermission
) -> bool:
    """Runs the organisation itself and nothing inside its teams: `can()` never reads this."""
    if not isinstance(actor, Principal):
        return False
    return org_allows(actor.org_role_in(organization_id), permission)


def assert_can_in_organization(
    actor: Principal, organization_id: OrganizationId, permission: OrgPermission
) -> None:
    if not can_in_organization(actor, organization_id, permission):
        raise ForbiddenError("You do not have access to this resource.")


@dataclass(frozen=True, slots=True)
class SessionGrant:
    session_id: UUID
    user_id: int
    lease_token: UUID | None = None
    turn_started_at: datetime | None = None
    mode: ChatMode = ChatMode.NORMAL


@dataclass(frozen=True, slots=True)
class OperatorPrincipal:
    operator_id: UUID
    workspace_id: WorkspaceId
    key_id: UUID
    risk_ceiling: RiskClass
    capabilities: frozenset[str] | None
    selector: Mapping[str, str] | None
    playbook_ids: frozenset[UUID] | None
    session: SessionGrant | None = None

    def covers_labels(self, labels: Mapping[str, str]) -> bool:
        return self.selector is None or all(
            labels.get(key) == value for key, value in self.selector.items()
        )

    def covers_playbook(self, playbook_id: UUID) -> bool:
        return self.playbook_ids is None or playbook_id in self.playbook_ids


@dataclass(frozen=True, slots=True)
class ScopedMachine:
    workspace_id: WorkspaceId
    labels: Mapping[str, str]


def assert_operator_can(
    caller: OperatorPrincipal,
    *,
    workspace_id: WorkspaceId,
    playbook_id: UUID | None = None,
    machines: Sequence[ScopedMachine] = (),
    creates_playbook: bool = False,
) -> None:
    if workspace_id != caller.workspace_id or any(
        machine.workspace_id != caller.workspace_id for machine in machines
    ):
        raise OperatorRefusedError("not_found", "Nothing by that id in this operator's workspace.")
    if creates_playbook and caller.playbook_ids is not None:
        raise OperatorRefusedError(
            "out_of_scope",
            "An operator limited to chosen playbooks cannot propose a new one.",
            bound="playbook_ids",
        )
    if playbook_id is not None and not caller.covers_playbook(playbook_id):
        raise OperatorRefusedError(
            "out_of_scope",
            "That playbook is outside the playbooks this operator may use.",
            bound="playbook_ids",
        )
    if not all(caller.covers_labels(machine.labels) for machine in machines):
        selector = ",".join(
            f"{key}={value}" for key, value in sorted((caller.selector or {}).items())
        )
        raise OperatorRefusedError(
            "out_of_scope",
            f"Every machine must carry the operator's selector {selector}; "
            "the whole call was refused.",
            bound=f"selector {selector}",
        )


def assert_chat_owns_request(caller: OperatorPrincipal, requested_for_user_id: int | None) -> None:
    """Inside a chat only the chat's person's own requests may be changed - an admin's chat
    included, so text read by the model cannot withdraw or replace someone else's (B5 F3)."""
    grant = caller.session
    if grant is not None and requested_for_user_id != grant.user_id:
        raise OperatorRefusedError(
            "out_of_scope",
            "This chat's person did not ask for that request, and may not change it here.",
            bound="session",
        )


def can_read_change_request(
    actor: Principal, workspace_id: WorkspaceId, requested_for_user_id: int | None, decided: bool
) -> bool:
    """An assistant's request stays with its person and the managers until a person decides it,
    since its text was written by a model that may have read that person's private chat (F2)."""
    if not can(actor, workspace_id, Permission.VIEW):
        return False
    if requested_for_user_id is None or decided:
        return True
    return requested_for_user_id == actor.user_id.value or can(
        actor, workspace_id, Permission.MANAGE
    )


@runtime_checkable
class PullableResource(Protocol):
    @property
    def is_public(self) -> bool: ...


@dataclass(frozen=True, slots=True)
class PullContext:
    """What a pull knows about its caller. `client_ip` is None when the address could not be
    established, which a public playbook tolerates and a private one does not."""

    client_ip: str | None
    # The role the presented token's owner holds in the playbook's workspace, if any. An
    # unknown, revoked or malformed token, or one whose owner is not a member, arrives here as
    # None: ignored, never an error (ACCESS_TOKENS_SPEC T5, WORKSPACES_SPEC K8).
    token_role: Role | None = None
    # A live machine token of the playbook's workspace whose scope covers it (MACHINES_SPEC M4).
    machine_token: bool = False


def can_pull(
    context: PullContext, playbook: PullableResource, rules: Sequence[NetworkRule] = ()
) -> bool:
    """A deny rule wins over everything, a token included. Otherwise a member's token, or a
    machine token that covers the playbook, opens it whatever its visibility, and without one
    the IP rules decide."""
    if ip_denied(rules=rules, client_ip=context.client_ip):
        return False
    if context.machine_token or allows(context.token_role, Permission.VIEW):
        return True
    return ip_rules_allow(is_public=playbook.is_public, rules=rules, client_ip=context.client_ip)


def assert_can_pull(
    context: PullContext, playbook: PullableResource, rules: Sequence[NetworkRule] = ()
) -> None:
    """Raises `NotFoundError`, never `ForbiddenError`: a private playbook must not be
    confirmed to exist to somebody who was not told about it. The owner API answers 403 for
    the same resource, because hiding it from a known actor buys nothing and would make
    "deleted" and "not yours" the same answer.

    A pull refused by an IP rule is the same 404, so that a network outside the list learns
    nothing about whether the playbook exists.
    """
    if not can_pull(context, playbook, rules):
        raise NotFoundError("No such script.")
