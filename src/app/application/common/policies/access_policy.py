"""The single place every access decision goes through.

Two questions live here, and deliberately not in a handler: may this actor do this in a
workspace, and may this request pull this playbook. Tenancy arrived as a change to these
functions (`WORKSPACES_SPEC.md` K5) rather than as checks scattered across routers.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Final, Protocol, runtime_checkable

from src.app.core.errors.base import ForbiddenError, NotFoundError
from src.app.domain.playbooks.value_objects.ip_rule import ip_denied, ip_rules_allow
from src.app.domain.workspaces.value_objects import Role

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from src.app.domain.playbooks.value_objects.ip_rule import NetworkRule
    from src.app.domain.users.value_objects.user_id import UserId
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
    roles: Mapping[WorkspaceId, Role]

    def role_in(self, workspace_id: WorkspaceId) -> Role | None:
        return self.roles.get(workspace_id)


def allows(role: Role | None, permission: Permission) -> bool:
    return role is not None and role.at_least(_LEAST_ROLE[permission])


def can(actor: Principal, workspace_id: WorkspaceId, permission: Permission) -> bool:
    return allows(actor.role_in(workspace_id), permission)


def assert_can(actor: Principal, workspace_id: WorkspaceId, permission: Permission) -> None:
    if not can(actor, workspace_id, permission):
        raise ForbiddenError("You do not have access to this resource.")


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
