"""The installer's text (ONBOARDING_PLAN O0b): it runs as root on strangers' machines, so it must
pass shellcheck as POSIX sh, and no configured value may ever leave its quotes."""

from __future__ import annotations

import subprocess

import pytest

from src.app.domain.fleet.install_script import CliRelease, install_script

RELEASE = CliRelease(
    version="1.2.3",
    sha256_amd64="a" * 64,
    sha256_arm64="b" * 64,
    releases_url="https://github.com/script-sh/cli/releases/download",
)


def test_the_rendered_script_is_shellcheck_clean_posix_sh() -> None:
    script = install_script(RELEASE, server="https://api.example.com", key_id="0123456789ABCDEF")

    checked = subprocess.run(
        ["shellcheck", "--shell=sh", "--severity=style", "-"],
        input=script,
        capture_output=True,
        text=True,
        check=False,
    )

    assert checked.returncode == 0, checked.stdout
    assert script.startswith("#!/bin/sh\n")


@pytest.mark.parametrize(
    ("server", "release"),
    [
        ("https://api.example.com'; rm -rf / #", RELEASE),
        ("https://api.example.com", CliRelease("1.2.3'", "a" * 64, "b" * 64, "https://x.io")),
        ("https://api.example.com", CliRelease("1.2.3", "a" * 63 + "'", "b" * 64, "https://x.io")),
        ("https://api.example.com", CliRelease("1.2.3", "a" * 64, "b" * 64, "https://x.io/'$(id)")),
        ("http://api.example.com", RELEASE),
        ("https://api.example.com", CliRelease("1.2.3", "a" * 64, "b" * 64, "http://x.io/r")),
    ],
)
def test_a_value_that_could_leave_its_quotes_or_drop_tls_is_refused(
    server: str, release: CliRelease
) -> None:
    with pytest.raises(ValueError, match="malformed"):
        install_script(release, server=server, key_id="0123456789ABCDEF")
