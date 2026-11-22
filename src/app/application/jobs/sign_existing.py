"""The one-off backfill of `version_signatures` (SIGNING_V2 V6): every version servable now - not
revoked, not pending, not rejected - gets the signature it would have got when it became servable.
Run once at deploy, and again whenever signing is turned on. Idempotent."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.application.playbooks.services.version_signing import VersionSigning
    from src.app.domain.playbooks.repositories.signature_repository import (
        VersionSignatureRepository,
    )

BATCH: Final = 200


class SigningOffError(Exception):
    pass


class SignExisting:
    def __init__(
        self,
        signatures: VersionSignatureRepository,
        signing: VersionSigning,
        unit_of_work: UnitOfWork,
        batch: int = BATCH,
    ) -> None:
        self._signatures = signatures
        self._signing = signing
        self._unit_of_work = unit_of_work
        self._batch = batch

    async def execute(self) -> int:
        if not self._signing.enabled:
            raise SigningOffError
        signed = 0
        after = None
        while True:
            found = await self._signatures.servable_unsigned(after, self._batch)
            signed += await self._signing.sign_all(found)
            await self._unit_of_work.commit()
            if len(found) < self._batch:
                return signed
            after = found[-1]
