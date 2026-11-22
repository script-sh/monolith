"""`/signature` serves what was stored when the version became servable (SIGNING_V2 V1): a version
with no row is `NotSignedError`, and the signer is never asked to sign on request."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest

from src.app.application.common.ports.script_signer import PublicKey, ScriptSigner
from src.app.application.playbooks.use_cases.pull_script import PulledScript, PullScript
from src.app.application.playbooks.use_cases.sign_script import NotSignedError, SignScript
from src.app.domain.playbooks.repositories.signature_repository import (
    StoredSignature,
    VersionSignatureRepository,
)
from src.app.domain.playbooks.value_objects.identifiers import VersionId

if TYPE_CHECKING:
    from collections.abc import Mapping

VERSION = VersionId(uuid.UUID("01900000-0000-7000-8000-000000000001"))


class RecordingSigner(ScriptSigner):
    def __init__(self) -> None:
        self.signed: list[str] = []

    def public_key(self) -> PublicKey | None:
        return PublicKey(key_id="0123456789ABCDEF", public_key="RWQ")

    def sign(self, script: bytes, comment: str) -> str | None:
        self.signed.append(comment)
        return "made on request"


class Servable(PullScript):
    def __init__(self) -> None:
        pass

    async def execute(
        self,
        raw_id: str,
        *,
        client_ip: str | None,
        count: bool,
        bearer: str | None = None,
        user_agent: str | None = None,
        cached_hash: str | None = None,
    ) -> PulledScript:
        return PulledScript(
            script="echo hi\n", content_hash="ab" * 32, pinned=True, version_id=VERSION
        )


class Stored(VersionSignatureRepository):
    def __init__(self, rows: Mapping[VersionId, StoredSignature]) -> None:
        self._rows = rows

    async def add(self, version_id: VersionId, key_id: str, signature: str) -> None:
        raise AssertionError("nothing is stored on request")

    async def get(self, version_id: VersionId) -> StoredSignature | None:
        return self._rows.get(version_id)

    async def servable_unsigned(self, after: VersionId | None, limit: int) -> list[VersionId]:
        return []


async def test_a_servable_version_without_a_row_is_not_signed_on_request() -> None:
    signer = RecordingSigner()
    stored = StoredSignature(key_id="0123456789ABCDEF", signature="made at publish")

    with pytest.raises(NotSignedError):
        await SignScript(Servable(), signer, Stored({})).execute(
            str(VERSION.value), client_ip=None, bearer=None
        )
    found = await SignScript(Servable(), signer, Stored({VERSION: stored})).execute(
        str(VERSION.value), client_ip=None, bearer=None
    )

    assert signer.signed == []
    assert found.text == "made at publish"
