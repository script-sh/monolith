"""The agent's installer run as root on Debian (curl) and Alpine (busybox wget), piped on stdin as
`curl … | sudo sh -s -- --token …` pipes it, against a fake release server on this host serving a
fake `scriptsh` that records what it was given (ONBOARDING_PLAN O0b)."""

from __future__ import annotations

import hashlib
import subprocess
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING

import pytest

from src.app.domain.fleet.install_script import CliRelease, install_script
from tests.shell.test_compiled_scripts import (
    ALPINE,
    DEBIAN,
    PACKAGE_TIMEOUT_SECONDS,
    PLAIN_TIMEOUT_SECONDS,
    Box,
)

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

pytestmark = pytest.mark.shell

VERSION = "1.2.3"
KEY_ID = "0123456789ABCDEF"
SERVER = "https://api.example.com"
TOKEN = "ssmt_" + "Tk7-x_" * 7

FAKE_SCRIPTSH = """#!/bin/sh
echo {arch} > /tmp/fake-arch
printf '%s\\n' "$@" > /tmp/fake-argv
cat > /tmp/fake-stdin
for process in /proc/[0-9]*; do
    tr '\\000' ' ' < "$process/cmdline" 2>/dev/null && echo
done > /tmp/fake-ps
tr '\\000' '\\n' < /proc/$$/environ > /tmp/fake-environ
"""
FAKES = {arch: FAKE_SCRIPTSH.format(arch=arch).encode() for arch in ("amd64", "arm64")}
PINS = {arch: hashlib.sha256(binary).hexdigest() for arch, binary in FAKES.items()}
FAKE_UNAME = """#!/bin/sh
if [ "$1" = -m ]; then echo aarch64; else exec /bin/uname "$@"; fi
"""
FAKE_GETCONF = "#!/bin/sh\necho 32\n"


class _Quiet(SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        return


@pytest.fixture(scope="module")
def releases(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    root: Path = tmp_path_factory.mktemp("releases")
    for arch, fake in FAKES.items():
        binary = root / f"v{VERSION}" / f"scriptsh-linux-{arch}"
        binary.parent.mkdir(exist_ok=True)
        binary.write_bytes(fake)
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(_Quiet, directory=str(root)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()


@pytest.fixture(scope="module", params=[DEBIAN, ALPINE])
def box(request: pytest.FixtureRequest) -> Iterator[Box]:
    opened = Box(request.param)
    try:
        if request.param == DEBIAN:
            opened.install("curl")
        opened.sh("mkdir -p /run/systemd/system")
        put(opened, "/usr/local/sbin/systemctl", "#!/bin/sh\nexit 0\n")
        yield opened
    finally:
        opened.remove()


def script(releases: str, *, amd64: str = PINS["amd64"], arm64: str = PINS["arm64"]) -> str:
    return install_script(CliRelease(VERSION, amd64, arm64, releases), server=SERVER, key_id=KEY_ID)


def put(box: Box, path: str, content: str, mode: str = "0755") -> None:
    subprocess.run(
        [
            "docker",
            "exec",
            "-i",
            box.container,
            "sh",
            "-c",
            f"mkdir -p $(dirname {path}) && cat > {path} && chmod {mode} {path}",
        ],
        input=content,
        text=True,
        check=True,
        timeout=PLAIN_TIMEOUT_SECONDS,
    )


def install(box: Box, text: str) -> subprocess.CompletedProcess[str]:
    box.sh("rm -f /usr/local/bin/scriptsh /tmp/fake-* /tmp/tmp.*")
    return subprocess.run(
        ["docker", "exec", "-i", box.container, "sh", "-s", "--", "--token", TOKEN],
        input=text,
        capture_output=True,
        text=True,
        timeout=PACKAGE_TIMEOUT_SECONDS,
    )


def read(box: Box, path: str) -> str:
    return subprocess.run(
        ["docker", "exec", box.container, "cat", path],
        capture_output=True,
        text=True,
        check=True,
        timeout=PLAIN_TIMEOUT_SECONDS,
    ).stdout


def installed_nothing(box: Box) -> bool:
    return box.sh(
        "ls -a /usr/local/bin/ | grep -c scriptsh; ls /tmp | grep -c '^tmp\\.'; "
        "ls /tmp | grep -c '^fake-'; true"
    ).split() == ["0", "0", "0"]


def test_it_installs_the_pinned_binary_and_hands_it_the_token_on_stdin_only(
    box: Box, releases: str
) -> None:
    ran = install(box, script(releases))
    argv = read(box, "/tmp/fake-argv").splitlines()
    holding_the_token = [line for line in read(box, "/tmp/fake-ps").splitlines() if TOKEN in line]

    assert ran.returncode == 0, ran.stderr
    assert read(box, "/tmp/fake-arch") == "amd64\n"
    assert box.sh("stat -c %a /usr/local/bin/scriptsh") == "755"
    assert argv == ["agent", "install", "--server", SERVER, "--key-id", KEY_ID, "--token-stdin"]
    assert read(box, "/tmp/fake-stdin") == TOKEN + "\n"
    assert TOKEN not in read(box, "/tmp/fake-environ")
    assert all(line.startswith("sh -s -- --token ") for line in holding_the_token)
    assert TOKEN not in ran.stdout + ran.stderr


def test_a_wrong_checksum_installs_nothing_and_runs_nothing(box: Box, releases: str) -> None:
    ran = install(box, script(releases, amd64="0" * 64))

    assert ran.returncode != 0
    assert "nothing was installed" in ran.stderr
    assert installed_nothing(box)
    assert TOKEN not in ran.stdout + ran.stderr


def test_an_arm64_machine_gets_the_arm64_binary_by_its_own_pin(box: Box, releases: str) -> None:
    put(box, "/usr/local/sbin/uname", FAKE_UNAME)
    try:
        ran = install(box, script(releases))
        arch = read(box, "/tmp/fake-arch")
        swapped = install(box, script(releases, amd64=PINS["arm64"], arm64=PINS["amd64"]))
        after_swap = installed_nothing(box)
    finally:
        box.sh("rm -f /usr/local/sbin/uname")

    assert ran.returncode == 0, ran.stderr
    assert arch == "arm64\n"
    assert swapped.returncode != 0
    assert after_swap


def test_a_32_bit_userland_is_refused_before_downloading(box: Box, releases: str) -> None:
    put(box, "/usr/local/sbin/getconf", FAKE_GETCONF)
    try:
        ran = install(box, script(releases))
    finally:
        box.sh("rm -f /usr/local/sbin/getconf")

    assert ran.returncode != 0
    assert "32-bit" in ran.stderr
    assert "Downloading" not in ran.stdout
    assert installed_nothing(box)


def test_a_server_without_systemd_is_refused_before_downloading(box: Box, releases: str) -> None:
    box.sh("mv /run/systemd/system /run/systemd/away")
    try:
        ran = install(box, script(releases))
    finally:
        box.sh("mv /run/systemd/away /run/systemd/system")

    assert ran.returncode != 0
    assert "systemd" in ran.stderr
    assert "Downloading" not in ran.stdout
    assert installed_nothing(box)


def test_no_prefix_of_the_script_installs_or_runs_anything(box: Box, releases: str) -> None:
    """A download cut anywhere: every prefix short of the closing `main "$@"` is fed to `sh` with a
    valid token, the right pins and a reachable release, so any prefix that did work would show."""
    text = script(releases)
    box.sh("rm -f /usr/local/bin/scriptsh /tmp/fake-* /tmp/tmp.*")
    put(box, "/tmp/install.sh", text, mode="0644")
    shortest_complete = len(text.encode()) - 1

    box.sh(
        f"n=1; while [ $n -lt {shortest_complete} ]; do "
        f"head -c $n /tmp/install.sh | sh -s -- --token {TOKEN} >/dev/null 2>&1; "
        "n=$((n + 1)); done; rm -f /tmp/install.sh",
        timeout=PACKAGE_TIMEOUT_SECONDS,
    )

    assert text.endswith('\nmain "$@"\n')
    assert installed_nothing(box)
