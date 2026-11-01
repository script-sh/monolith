"""Who a pull or a run report came from, as the audit records it (`MACHINES_SPEC.md` M12-M13)."""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from src.app.domain.users.value_objects.user_id import UserId

IPV4_NETWORK: Final = 24
IPV6_NETWORK: Final = 48


class OriginKind(StrEnum):
    MEMBER = "member"
    MACHINE = "machine"
    ANONYMOUS = "anonymous"


def recorded_address(client_ip: str | None, *, anonymous: bool, public: bool) -> str | None:
    """M13: a stranger pulling a public playbook leaves their network, never their address.
    Decided before anything is written, so the full address is never stored at all."""
    if client_ip is None or not (anonymous and public):
        return client_ip
    address = ipaddress.ip_address(client_ip)
    prefix = IPV4_NETWORK if address.version == 4 else IPV6_NETWORK
    return str(ipaddress.ip_network(f"{address}/{prefix}", strict=False))


@dataclass(frozen=True, slots=True)
class Origin:
    kind: OriginKind
    address: str | None
    user_id: UserId | None = None
    api_token_id: int | None = None
    machine_token_id: int | None = None
    machine_id: str | None = None

    @classmethod
    def anonymous(cls, client_ip: str | None, *, public: bool) -> Origin:
        return cls(
            kind=OriginKind.ANONYMOUS,
            address=recorded_address(client_ip, anonymous=True, public=public),
        )

    @classmethod
    def member(cls, client_ip: str | None, user_id: UserId, api_token_id: int) -> Origin:
        return cls(
            kind=OriginKind.MEMBER,
            address=client_ip,
            user_id=user_id,
            api_token_id=api_token_id,
        )

    @classmethod
    def machine(
        cls, client_ip: str | None, machine_token_id: int, machine_id: str | None = None
    ) -> Origin:
        """`machine_id` is set for an enrolled server (`FLEET_SPEC.md` E6), which then has a row of
        its own instead of sharing its token's."""
        return cls(
            kind=OriginKind.MACHINE,
            address=client_ip,
            machine_token_id=machine_token_id,
            machine_id=machine_id,
        )

    @property
    def key(self) -> str:
        """What one row of the Machines tab groups by: the token that granted the pull, or
        the address when nothing did."""
        if self.machine_id is not None:
            return f"host:{self.machine_id}"
        if self.machine_token_id is not None:
            return f"machine:{self.machine_token_id}"
        if self.api_token_id is not None:
            return f"token:{self.api_token_id}"
        return f"ip:{self.address or 'unknown'}"
