"""`GET /pull/{id}/signature` (`SIGNED_SCRIPTS_SPEC.md`)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from src.app.application.common.ports.script_signer import ScriptSigner
    from src.app.application.playbooks.use_cases.pull_script import PullScript


class SigningDisabledError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class ScriptSignature:
    text: str
    content_hash: str
    pinned: bool


class SignScript:
    def __init__(self, pull_script: PullScript, signer: ScriptSigner) -> None:
        self._pull_script = pull_script
        self._signer = signer

    async def execute(
        self, raw_id: str, *, client_ip: str | None, bearer: str | None
    ) -> ScriptSignature:
        """Every check a `HEAD` of the link meets, and nothing it would not spend (S5)."""
        if self._signer.public_key() is None:
            raise SigningDisabledError
        pulled = await self._pull_script.execute(
            raw_id, client_ip=client_ip, count=False, bearer=bearer
        )
        text = self._signer.sign(
            pulled.script.encode(),
            f"script.sh version={pulled.version_id.value} sha256={pulled.content_hash}",
        )
        if text is None:
            raise SigningDisabledError
        return ScriptSignature(text=text, content_hash=pulled.content_hash, pinned=pulled.pinned)
