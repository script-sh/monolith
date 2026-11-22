"""`GET /pull/{id}/signature` (`SIGNED_SCRIPTS_SPEC.md`): the signature stored when the version
became servable, behind every check a `HEAD` of the link meets (S5). Nothing is signed here."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from src.app.application.common.ports.script_signer import ScriptSigner
    from src.app.application.playbooks.use_cases.pull_script import PullScript
    from src.app.domain.playbooks.repositories.signature_repository import (
        VersionSignatureRepository,
    )


class SigningDisabledError(Exception):
    pass


class NotSignedError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class ScriptSignature:
    text: str
    content_hash: str
    pinned: bool


class SignScript:
    def __init__(
        self,
        pull_script: PullScript,
        signer: ScriptSigner,
        signatures: VersionSignatureRepository,
    ) -> None:
        self._pull_script = pull_script
        self._signer = signer
        self._signatures = signatures

    async def execute(
        self, raw_id: str, *, client_ip: str | None, bearer: str | None
    ) -> ScriptSignature:
        if self._signer.public_key() is None:
            raise SigningDisabledError
        pulled = await self._pull_script.execute(
            raw_id, client_ip=client_ip, count=False, bearer=bearer
        )
        stored = await self._signatures.get(pulled.version_id)
        if stored is None:
            raise NotSignedError
        return ScriptSignature(
            text=stored.signature, content_hash=pulled.content_hash, pinned=pulled.pinned
        )
