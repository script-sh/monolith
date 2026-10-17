"""The bytes a pull serves, stored once and never rewritten.

Storing the compiled script rather than compiling per request is what lets the gate check exactly
what will be served: compiling on the fly would mean a later compiler change silently alters what
a pinned URL returns, and the stamp beside it would attest to a check of different bytes.

Rewriting is therefore not an operation. A compiler fix reaches new versions only; output that
turns out to be dangerous is handled with the kill switch that already exists - `revoked_at` on
the version, answering 410 - because a pinned link that quietly changes content is not pinned.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Self

if TYPE_CHECKING:
    from src.app.domain.playbooks.value_objects.identifiers import VersionId


@dataclass(frozen=True, slots=True)
class CompiledScript:
    version_id: VersionId
    script: str
    byte_size: int
    content_hash: str
    compiler_version: int
    gate_version: str
    created_at: datetime

    @classmethod
    def build(
        cls,
        *,
        version_id: VersionId,
        script: str,
        compiler_version: int,
        gate_version: str,
        at: datetime | None = None,
    ) -> Self:
        """The hash and the size are derived here rather than passed in, so no caller can store a
        row whose `content_hash` describes something other than its `script` - and the hash is
        what `/pull` hands out as an ETag.
        """
        encoded = script.encode()
        return cls(
            version_id=version_id,
            script=script,
            byte_size=len(encoded),
            content_hash=hashlib.sha256(encoded).hexdigest(),
            compiler_version=compiler_version,
            gate_version=gate_version,
            created_at=at or datetime.now(UTC),
        )
