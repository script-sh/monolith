"""A job's signature (`COMMAND_CHANNEL_SPEC.md`): its trusted comment, signed as its own
message."""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING

from src.app.domain.machine_jobs.job import LEASE
from src.app.domain.signing.comments import job_comment, job_comment_v2

if TYPE_CHECKING:
    import uuid
    from datetime import datetime

    from src.app.application.common.ports.script_signer import ScriptSigner
    from src.app.domain.machine_jobs.job import JobKind


def sign_job(
    signer: ScriptSigner,
    *,
    job_id: uuid.UUID,
    machine_id: uuid.UUID,
    kind: JobKind,
    version_id: uuid.UUID | None,
    expires_at: datetime,
    params: str = "{}",
) -> str | None:
    """`not_after` is the row's `expires_at` on the database clock plus one lease, in whole
    seconds rounded down. None when signing is off."""
    key = signer.public_key()
    if key is None:
        return None
    not_after = int((expires_at + LEASE).timestamp())
    if version_id is None:
        versionless = job_comment_v2(
            job_id=job_id,
            machine_id=machine_id,
            kind=kind.value,
            params_sha256=hashlib.sha256(params.encode()).hexdigest(),
            not_after=not_after,
            key_id=key.key_id,
        )
        return signer.sign(versionless.encode(), versionless)
    comment = job_comment(
        job_id=job_id,
        machine_id=machine_id,
        kind=kind.value,
        version_id=version_id,
        not_after=not_after,
        key_id=key.key_id,
    )
    return signer.sign(comment.encode(), comment)
