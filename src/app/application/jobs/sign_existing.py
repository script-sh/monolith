"""The one-off backfill of `version_signatures` (SIGNING_V2 V6): every version servable now - not
revoked, not pending, not rejected - gets the signature it would have got when it became servable.
A workspace that switched four-eyes off before switching off approved what waited still holds
pending rows that `/pull` serves; they are approved first, as switching off approves them today
(`ApprovalRequests.release`, reason four-eyes off, decided by nobody), and signed with them.
Run once at deploy, and again whenever signing is turned on. Idempotent."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.application.playbooks.services.approval_requests import ApprovalRequests
    from src.app.application.playbooks.services.version_signing import VersionSigning
    from src.app.domain.playbooks.repositories.approval_repository import ApprovalRepository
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
        approvals: ApprovalRepository,
        release: ApprovalRequests,
        unit_of_work: UnitOfWork,
        batch: int = BATCH,
    ) -> None:
        self._signatures = signatures
        self._signing = signing
        self._approvals = approvals
        self._release = release
        self._unit_of_work = unit_of_work
        self._batch = batch

    async def execute(self) -> int:
        if not self._signing.enabled:
            raise SigningOffError
        signed = 0
        for workspace_id in await self._approvals.waiting_without_four_eyes():
            released = await self._release.release(
                workspace_id=workspace_id, by=None, at=datetime.now(UTC)
            )
            await self._unit_of_work.commit()
            signed += len(released)
        after = None
        while True:
            found = await self._signatures.servable_unsigned(after, self._batch)
            signed += await self._signing.sign_all(found)
            await self._unit_of_work.commit()
            if len(found) < self._batch:
                return signed
            after = found[-1]
