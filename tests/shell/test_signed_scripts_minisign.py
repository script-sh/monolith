"""Our signatures against the real `minisign` (`SIGNED_SCRIPTS_SPEC.md` S2): the format is only
right if the verifier people already have accepts it."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

import pytest

from src.app.infrastructure.security.minisign import MinisignSigner
from tests.shell.test_compiled_scripts import (
    ALPINE,
    PACKAGE_TIMEOUT_SECONDS,
    PLAIN_TIMEOUT_SECONDS,
    Box,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

pytestmark = pytest.mark.shell

SCRIPT = b"#!/usr/bin/env bash\nset -euo pipefail\necho 'hello from script.sh'\n"
COMMENT = "script.sh version=0192f0c4-0000-7000-8000-000000000000 sha256=abc"


@pytest.fixture(scope="module")
def alpine() -> Iterator[Box]:
    opened = Box(ALPINE)
    try:
        opened.sh("apk add --no-cache minisign", timeout=PACKAGE_TIMEOUT_SECONDS)
        yield opened
    finally:
        subprocess.run(["docker", "rm", "-f", opened.container], capture_output=True, check=False)


def put(box: Box, path: str, content: bytes) -> None:
    subprocess.run(
        ["docker", "exec", "-i", box.container, "sh", "-c", f"cat > {path}"],
        input=content,
        check=True,
        timeout=PLAIN_TIMEOUT_SECONDS,
    )


def verify(
    box: Box, script: bytes, signature: str, public_key: str
) -> subprocess.CompletedProcess[str]:
    put(box, "/tmp/s.sh", script)
    put(box, "/tmp/s.sh.minisig", signature.encode())
    return subprocess.run(
        ["docker", "exec", box.container, "minisign", "-Vm", "/tmp/s.sh", "-P", public_key],
        capture_output=True,
        text=True,
        timeout=PLAIN_TIMEOUT_SECONDS,
    )


def test_minisign_accepts_our_signature_and_its_trusted_comment(alpine: Box) -> None:
    signer = MinisignSigner(bytes(range(32)))

    verified = verify(alpine, SCRIPT, signer.sign(SCRIPT, COMMENT), signer.public_key().public_key)

    assert verified.returncode == 0, verified.stderr
    assert f"Trusted comment: {COMMENT}" in verified.stdout


def test_minisign_refuses_one_changed_byte_and_another_key(alpine: Box) -> None:
    signer = MinisignSigner(bytes(range(32)))
    other = MinisignSigner(bytes(range(1, 33)))
    signature = signer.sign(SCRIPT, COMMENT)

    tampered = verify(
        alpine, SCRIPT.replace(b"hello", b"hellO"), signature, signer.public_key().public_key
    )
    foreign = verify(alpine, SCRIPT, signature, other.public_key().public_key)

    assert tampered.returncode != 0
    assert foreign.returncode != 0
