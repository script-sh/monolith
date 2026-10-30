"""An allow or deny rule on a playbook, and the decision a set of them makes.

Pure on purpose: `/pull` is the one endpoint with no account behind it, and the rule that decides
who it serves should be testable without a database or a request.
"""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Final, Protocol

from src.app.domain.playbooks.errors.playbook_errors import InvalidCidrError

if TYPE_CHECKING:
    from collections.abc import Iterable
    from datetime import datetime

    from src.app.domain.playbooks.value_objects.identifiers import PlaybookId

type IpNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network
type IpAddress = ipaddress.IPv4Address | ipaddress.IPv6Address

MAX_RULES_PER_PLAYBOOK: Final = 50


class IpRuleMode(StrEnum):
    ALLOW = "allow"
    DENY = "deny"


def parse_cidr(raw: str) -> IpNetwork:
    """A bare address is one host. A network written with host bits set is refused rather than
    widened: in an access list `10.0.0.1/8` is far likelier a typo for `/32` than a request for
    sixteen million addresses, and silently granting the larger reading is the dangerous one."""
    text = raw.strip()
    try:
        return ipaddress.ip_network(text, strict=True)
    except ValueError as exc:
        try:
            loose = ipaddress.ip_network(text, strict=False)
        except ValueError:
            raise InvalidCidrError(f"{raw!r} is not an IP address or CIDR range.") from exc
        host = text.split("/", 1)[0]
        raise InvalidCidrError(
            f"{raw!r} has host bits set. Did you mean {loose} (the whole range) "
            f"or {host}/{loose.max_prefixlen} (that one address)?"
        ) from exc


def parse_client_address(raw: str | None) -> IpAddress | None:
    """An IPv4 client reaching a dual-stack proxy arrives as `::ffff:a.b.c.d`; unwrapped here,
    or an IPv4 rule would never match a client plainly inside it."""
    if raw is None:
        return None
    try:
        address = ipaddress.ip_address(raw.strip())
    except ValueError:
        return None
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped
    return address


class NetworkRule(Protocol):
    """What the decision needs from a rule, whether it hangs off a playbook or a whole workspace
    (`POLICIES_SPEC.md` P1): both are evaluated as one list."""

    @property
    def mode(self) -> IpRuleMode: ...

    def matches(self, address: IpAddress) -> bool: ...


@dataclass(frozen=True, slots=True)
class IpRule:
    playbook_id: PlaybookId
    mode: IpRuleMode
    network: IpNetwork
    id: int | None = None
    created_at: datetime | None = None

    def matches(self, address: IpAddress) -> bool:
        return address.version == self.network.version and address in self.network


def ip_rules_allow(*, is_public: bool, rules: Iterable[NetworkRule], client_ip: str | None) -> bool:
    """Deny applies in both visibilities and wins over allow. Allow only opens a private
    playbook - on a public one the door is already open, so an allow rule there is inert.

    An address that cannot be established serves a public playbook and refuses a private one.
    Failing closed on public would let a misconfigured proxy-hop count take down every public
    link to enforce a deny rule; a private playbook is default-deny, so an unknown address is
    simply not on its list.
    """
    rule_list = list(rules)
    address = parse_client_address(client_ip)
    if address is None:
        return is_public
    if any(rule.mode is IpRuleMode.DENY and rule.matches(address) for rule in rule_list):
        return False
    if is_public:
        return True
    return any(rule.mode is IpRuleMode.ALLOW and rule.matches(address) for rule in rule_list)


def ip_denied(*, rules: Iterable[NetworkRule], client_ip: str | None) -> bool:
    """Whether a deny rule matches. An address that cannot be established matches nothing."""
    address = parse_client_address(client_ip)
    if address is None:
        return False
    return any(rule.mode is IpRuleMode.DENY and rule.matches(address) for rule in rules)
