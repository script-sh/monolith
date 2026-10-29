"""The decision a set of IP rules makes, without a database or a request.

Each row is one of the ways an access list goes wrong silently: a rule that is stored and never
consulted, a precedence that lets the wrong one win, or a parser that widens what was typed.
"""

from __future__ import annotations

import uuid

import pytest

from src.app.domain.playbooks.errors.playbook_errors import InvalidCidrError
from src.app.domain.playbooks.value_objects.identifiers import PlaybookId
from src.app.domain.playbooks.value_objects.ip_rule import (
    IpRule,
    IpRuleMode,
    ip_rules_allow,
    parse_cidr,
)

PLAYBOOK = PlaybookId(uuid.UUID("01a16ac8-0000-7000-8000-000000000000"))
INSIDE = "203.0.113.7"
OUTSIDE = "198.51.100.9"


def rule(mode: IpRuleMode, cidr: str) -> IpRule:
    return IpRule(playbook_id=PLAYBOOK, mode=mode, network=parse_cidr(cidr))


ALLOW = rule(IpRuleMode.ALLOW, "203.0.113.0/24")
DENY = rule(IpRuleMode.DENY, "203.0.113.0/24")


class TestAPublicPlaybook:
    def test_is_served_to_everyone_with_no_rules(self) -> None:
        assert ip_rules_allow(is_public=True, rules=[], client_ip=OUTSIDE)

    def test_refuses_an_address_inside_a_deny_rule(self) -> None:
        assert not ip_rules_allow(is_public=True, rules=[DENY], client_ip=INSIDE)
        assert ip_rules_allow(is_public=True, rules=[DENY], client_ip=OUTSIDE)

    def test_ignores_allow_rules_rather_than_closing_to_everyone_else(self) -> None:
        """An allow rule on a public playbook opens a door that is already open. Reading it as a
        restriction would make the owner's playbook vanish for everyone outside one range."""
        assert ip_rules_allow(is_public=True, rules=[ALLOW], client_ip=OUTSIDE)


class TestAPrivatePlaybook:
    def test_is_served_only_inside_an_allow_rule(self) -> None:
        assert ip_rules_allow(is_public=False, rules=[ALLOW], client_ip=INSIDE)
        assert not ip_rules_allow(is_public=False, rules=[ALLOW], client_ip=OUTSIDE)

    def test_with_no_rules_is_served_to_nobody(self) -> None:
        assert not ip_rules_allow(is_public=False, rules=[], client_ip=INSIDE)

    def test_lets_deny_win_over_allow(self) -> None:
        host = rule(IpRuleMode.DENY, "203.0.113.7/32")

        assert not ip_rules_allow(is_public=False, rules=[ALLOW, host], client_ip=INSIDE)
        assert ip_rules_allow(is_public=False, rules=[ALLOW, host], client_ip="203.0.113.8")


class TestAnAddressThatCouldNotBeEstablished:
    """A misconfigured proxy-hop count returns None for every request. Failing closed on public
    would take every public link down to enforce a deny rule; a private playbook is default-deny,
    so not knowing the address is simply not being on its list."""

    @pytest.mark.parametrize("unknown", [None, "", "not-an-address"])
    def test_serves_a_public_playbook_even_with_deny_rules(self, unknown: str | None) -> None:
        assert ip_rules_allow(is_public=True, rules=[DENY], client_ip=unknown)

    @pytest.mark.parametrize("unknown", [None, "", "not-an-address"])
    def test_refuses_a_private_playbook_even_with_allow_rules(self, unknown: str | None) -> None:
        assert not ip_rules_allow(is_public=False, rules=[ALLOW], client_ip=unknown)


def test_an_ipv4_client_seen_through_a_dual_stack_proxy_matches_its_ipv4_rule() -> None:
    assert ip_rules_allow(is_public=False, rules=[ALLOW], client_ip="::ffff:203.0.113.7")
    assert not ip_rules_allow(is_public=True, rules=[DENY], client_ip="::ffff:203.0.113.7")


def test_an_ipv6_rule_matches_an_ipv6_client_and_not_an_ipv4_one() -> None:
    v6 = rule(IpRuleMode.ALLOW, "2001:db8::/32")

    assert ip_rules_allow(is_public=False, rules=[v6], client_ip="2001:db8::1")
    assert not ip_rules_allow(is_public=False, rules=[v6], client_ip=INSIDE)


class TestParsing:
    def test_a_network_with_host_bits_set_is_refused_naming_both_readings(self) -> None:
        """In an access list, quietly reading `10.0.0.1/8` as the whole `/8` turns a probable typo
        for `/32` into sixteen million addresses."""
        with pytest.raises(InvalidCidrError) as refused:
            parse_cidr("10.0.0.1/8")

        assert "10.0.0.0/8" in str(refused.value)
        assert "10.0.0.1/32" in str(refused.value)

    @pytest.mark.parametrize(
        ("raw", "canonical"),
        [
            ("10.0.0.1", "10.0.0.1/32"),
            (" 10.0.0.0/8 ", "10.0.0.0/8"),
            ("2001:DB8::/32", "2001:db8::/32"),
        ],
    )
    def test_a_bare_address_is_one_host_and_everything_comes_back_canonical(
        self, raw: str, canonical: str
    ) -> None:
        assert str(parse_cidr(raw)) == canonical

    @pytest.mark.parametrize("raw", ["", "nope", "10.0.0.0/33", "300.1.1.1"])
    def test_garbage_is_refused(self, raw: str) -> None:
        with pytest.raises(InvalidCidrError):
            parse_cidr(raw)
