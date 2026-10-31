"""The minisign format (`SIGNED_SCRIPTS_SPEC.md` S2), written out so stock `minisign -V` accepts it.

A public key is `"Ed" || key id || key`; a signature line is `"ED" || key id || Ed25519(BLAKE2b-512
of the bytes)`, followed by the trusted comment and a global signature over the signature and that
comment, which is what makes the comment trustworthy.
"""

from __future__ import annotations

import hashlib
from base64 import b64encode
from typing import Final

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from src.app.application.common.ports.script_signer import PublicKey, ScriptSigner

PUBLIC_KEY_ALGORITHM: Final = b"Ed"
PREHASHED_ALGORITHM: Final = b"ED"
KEY_ID_BYTES: Final = 8


class MinisignSigner(ScriptSigner):
    def __init__(self, seed: bytes) -> None:
        self._key = Ed25519PrivateKey.from_private_bytes(seed)
        raw = self._key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        self._key_id = hashlib.blake2b(raw).digest()[:KEY_ID_BYTES]
        self._public = PublicKey(
            # minisign reads the id as a little-endian integer and prints it in hex.
            key_id=self._key_id[::-1].hex().upper(),
            public_key=b64encode(PUBLIC_KEY_ALGORITHM + self._key_id + raw).decode(),
        )

    @classmethod
    def from_hex(cls, seed: str) -> MinisignSigner:
        return cls(bytes.fromhex(seed))

    def public_key(self) -> PublicKey:
        return self._public

    def sign(self, script: bytes, comment: str) -> str:
        if "\n" in comment or "\r" in comment:
            raise ValueError("a trusted comment is one line")
        signature = self._key.sign(hashlib.blake2b(script).digest())
        trusted = comment.encode()
        global_signature = self._key.sign(signature + trusted)
        line = b64encode(PREHASHED_ALGORITHM + self._key_id + signature).decode()
        return (
            f"untrusted comment: signature from script.sh key {self._public.key_id}\n"
            f"{line}\n"
            f"trusted comment: {comment}\n"
            f"{b64encode(global_signature).decode()}\n"
        )
