"""`VULNERABILITIES_SPEC.md` V2, V4, V5."""

from __future__ import annotations

from typing import Any

import pytest

from src.app.domain.packages.advisories import (
    InstalledPackage,
    InvalidPackagesError,
    assess,
    ecosystem_for,
    parse_packages,
)


@pytest.mark.parametrize(
    ("os", "ecosystem"),
    [
        ("debian-12", "Debian:12"),
        ("ubuntu-24.04", "Ubuntu:24.04:LTS"),
        ("ubuntu-24.10", "Ubuntu:24.10"),
        ("ubuntu-23.04", "Ubuntu:23.04"),
        ("alpine-3.22.2", "Alpine:v3.22"),
        ("fedora-40", None),
        (None, None),
    ],
)
def test_the_ecosystem_is_the_name_osv_uses(os: str | None, ecosystem: str | None) -> None:
    assert ecosystem_for(os) == ecosystem


def test_packages_keep_a_plus_and_an_epoch_and_refuse_a_repeat() -> None:
    assert parse_packages("glibc=2.36-9+deb12u14,vim=2:9.0.1378-2", 10) == (
        InstalledPackage("glibc", "2.36-9+deb12u14"),
        InstalledPackage("vim", "2:9.0.1378-2"),
    )
    with pytest.raises(InvalidPackagesError):
        parse_packages("vim=1,vim=2", 10)
    with pytest.raises(InvalidPackagesError):
        parse_packages("Vim;rm=1", 10)


def advisory(advisory_id: str, *affected: tuple[str, str, list[dict[str, str]]]) -> dict[str, Any]:
    return {
        "id": advisory_id,
        "upstream": [f"CVE-{advisory_id[-9:]}"],
        "details": "A long\n  description",
        "affected": [
            {"package": {"ecosystem": ecosystem, "name": name}, "ranges": [{"events": events}]}
            for ecosystem, name, events in affected
        ],
    }


def test_a_fix_counts_only_for_this_distribution_and_package() -> None:
    """A fix shipped for Debian 11, or for another source package, is no fix for this machine."""
    fixed_here = advisory(
        "DEBIAN-CVE-2024-0001",
        ("Debian:12", "nginx", [{"introduced": "0"}, {"fixed": "1.22.1-9+deb12u1"}]),
    )
    fixed_elsewhere = advisory(
        "DEBIAN-CVE-2024-0002",
        ("Debian:11", "nginx", [{"introduced": "0"}, {"fixed": "1.18.0-6.1+deb11u4"}]),
        ("Debian:12", "nginx", [{"introduced": "0"}]),
        ("Debian:12", "angie", [{"introduced": "0"}, {"fixed": "1.5"}]),
    )

    found = assess([fixed_elsewhere, fixed_here], "Debian:12", "nginx")

    assert [(fix.advisory, fix.cve, fix.fixed) for fix in found.fixable] == [
        ("DEBIAN-CVE-2024-0001", "CVE-2024-0001", "1.22.1-9+deb12u1")
    ]
    assert found.fixable[0].summary == "A long description"
    assert found.unfixed == 1
