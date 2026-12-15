"""The trusted comments a signature binds (`SIGNED_SCRIPTS_SPEC.md` S12, S14).

Byte-exact: the agent (`cli/internal/minisign`) matches these with the patterns below, so a change
here is a protocol change on both sides. Every field is lower-case ASCII except the key id, which is
written as minisign prints it.

A script signature signs the served bytes. A job signature signs its own comment line as the
message (UTF-8, no trailing newline), so the line and the signature can never be separated.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    import uuid

SCRIPT_COMMENT_VERSION: Final = 2
JOB_COMMENT_VERSION: Final = 1
JOB_COMMENT_VERSION_2: Final = 2
SCRIPT_COMMENT_PREFIX: Final = f"script.sh {SCRIPT_COMMENT_VERSION} "
JOB_COMMENT_PREFIX: Final = f"script.sh-job {JOB_COMMENT_VERSION} "
JOB_COMMENT_PREFIX_2: Final = f"script.sh-job {JOB_COMMENT_VERSION_2} "

_UUID: Final = "[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_KEY_ID: Final = "[0-9A-F]{16}"

SCRIPT_COMMENT_PATTERN: Final = re.compile(
    rf"^script\.sh {SCRIPT_COMMENT_VERSION} playbook=({_UUID}) version=({_UUID}) "
    rf"number=([1-9][0-9]*) sha256=([0-9a-f]{{64}}) compiler=([1-9][0-9]*) key=({_KEY_ID})$"
)
JOB_COMMENT_PATTERN: Final = re.compile(
    rf"^script\.sh-job {JOB_COMMENT_VERSION} job=({_UUID}) machine=({_UUID}) "
    rf"kind=(apply|check) version=({_UUID}) not_after=([1-9][0-9]*) key=({_KEY_ID})$"
)
JOB_COMMENT_PATTERN_2: Final = re.compile(
    rf"^script\.sh-job {JOB_COMMENT_VERSION_2} job=({_UUID}) machine=({_UUID}) "
    rf"kind=(inspect|reboot) version= params_sha256=([0-9a-f]{{64}}) "
    rf"not_after=([1-9][0-9]*) key=({_KEY_ID})$"
)


def script_comment(
    *,
    playbook_id: uuid.UUID,
    version_id: uuid.UUID,
    number: int,
    sha256: str,
    compiler: int,
    key_id: str,
) -> str:
    return (
        f"{SCRIPT_COMMENT_PREFIX}playbook={playbook_id} version={version_id} number={number} "
        f"sha256={sha256} compiler={compiler} key={key_id}"
    )


def job_comment(
    *,
    job_id: uuid.UUID,
    machine_id: uuid.UUID,
    kind: str,
    version_id: uuid.UUID,
    not_after: int,
    key_id: str,
) -> str:
    return (
        f"{JOB_COMMENT_PREFIX}job={job_id} machine={machine_id} kind={kind} "
        f"version={version_id} not_after={not_after} key={key_id}"
    )


def job_comment_v2(
    *,
    job_id: uuid.UUID,
    machine_id: uuid.UUID,
    kind: str,
    params_sha256: str,
    not_after: int,
    key_id: str,
) -> str:
    """A job with no version (inspect, reboot). The params travel as the exact string whose hash is
    signed here; the agent checks the hash before it parses anything."""
    return (
        f"{JOB_COMMENT_PREFIX_2}job={job_id} machine={machine_id} kind={kind} "
        f"version= params_sha256={params_sha256} not_after={not_after} key={key_id}"
    )
