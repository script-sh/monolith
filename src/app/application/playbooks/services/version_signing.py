"""Signing a version when it becomes servable, never on request (`SIGNED_SCRIPTS_SPEC.md` S11)."""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING

from src.app.domain.signing.comments import script_comment

if TYPE_CHECKING:
    from collections.abc import Iterable

    from src.app.application.common.ports.script_signer import ScriptSigner
    from src.app.domain.playbooks.repositories.compiled_script_repository import (
        CompiledScriptRepository,
    )
    from src.app.domain.playbooks.repositories.signature_repository import (
        VersionSignatureRepository,
    )
    from src.app.domain.playbooks.repositories.version_repository import VersionRepository
    from src.app.domain.playbooks.value_objects.identifiers import VersionId


class VersionSigning:
    def __init__(
        self,
        signer: ScriptSigner,
        versions: VersionRepository,
        compiled: CompiledScriptRepository,
        signatures: VersionSignatureRepository,
    ) -> None:
        self._signer = signer
        self._versions = versions
        self._compiled = compiled
        self._signatures = signatures

    @property
    def enabled(self) -> bool:
        return self._signer.public_key() is not None

    async def sign(self, version_id: VersionId) -> bool:
        """False when signing is off, or the version is revoked or has nothing to serve. The hash
        in the comment is computed from the stored bytes here, never read from a column."""
        key = self._signer.public_key()
        if key is None:
            return False
        found = await self._versions.for_pull(version_id)
        if found is None or found[0].revoked_at is not None:
            return False
        version = found[0]
        compiled = await self._compiled.get(version_id)
        if compiled is None:
            return False
        script = compiled.script.encode()
        comment = script_comment(
            playbook_id=version.playbook_id.value,
            version_id=version.id.value,
            number=version.version_number,
            sha256=hashlib.sha256(script).hexdigest(),
            compiler=compiled.compiler_version,
            key_id=key.key_id,
        )
        signature = self._signer.sign(script, comment)
        if signature is None:
            return False
        await self._signatures.add(version_id, key.key_id, signature)
        return True

    async def sign_all(self, version_ids: Iterable[VersionId]) -> int:
        signed = 0
        for version_id in version_ids:
            signed += await self.sign(version_id)
        return signed
