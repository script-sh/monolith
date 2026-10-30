"""The single place every access decision goes through.

Two questions live here, and deliberately not in a handler: may this actor touch this
resource, and may this request pull this playbook. IP rules arrived as a change to these
functions rather than as checks scattered across routers; tenancy will do the same.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from src.app.core.errors.base import ForbiddenError, NotFoundError
from src.app.domain.playbooks.value_objects.ip_rule import ip_denied, ip_rules_allow

if TYPE_CHECKING:
    from collections.abc import Sequence

    from src.app.domain.playbooks.value_objects.ip_rule import IpRule


@runtime_checkable
class Actor(Protocol):
    @property
    def actor_id(self) -> int: ...


@runtime_checkable
class OwnedResource(Protocol):
    @property
    def owner_id(self) -> int: ...


def can_access(actor: Actor, resource: OwnedResource) -> bool:
    return actor.actor_id == resource.owner_id


def assert_can_access(actor: Actor, resource: OwnedResource) -> None:
    if not can_access(actor, resource):
        raise ForbiddenError("You do not have access to this resource.")


@runtime_checkable
class PullableResource(Protocol):
    @property
    def is_public(self) -> bool: ...

    @property
    def owner_id(self) -> int: ...


@dataclass(frozen=True, slots=True)
class PullContext:
    """What a pull knows about its caller. `client_ip` is None when the address could not be
    established, which a public playbook tolerates and a private one does not."""

    client_ip: str | None
    # The owner of a valid access token presented with the request, if any. An unknown, revoked
    # or malformed token arrives here as None: ignored, never an error (ACCESS_TOKENS_SPEC T5).
    token_owner: int | None = None


def can_pull(
    context: PullContext, playbook: PullableResource, rules: Sequence[IpRule] = ()
) -> bool:
    """A deny rule wins over everything, a token included. Otherwise the owner's own token opens
    the playbook whatever its visibility, and without one the IP rules decide (T4)."""
    if ip_denied(rules=rules, client_ip=context.client_ip):
        return False
    if context.token_owner is not None and context.token_owner == playbook.owner_id:
        return True
    return ip_rules_allow(is_public=playbook.is_public, rules=rules, client_ip=context.client_ip)


def assert_can_pull(
    context: PullContext, playbook: PullableResource, rules: Sequence[IpRule] = ()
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
