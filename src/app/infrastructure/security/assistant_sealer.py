from __future__ import annotations

from typing import TYPE_CHECKING, Final

from src.app.application.common.ports.assistant_keys import AssistantSealer
from src.app.application.common.ports.secret_box import SecretBoxUnavailableError
from src.app.infrastructure.security.aes_secret_box import AesSecretBox

if TYPE_CHECKING:
    import uuid

CONTEXT_PREFIX: Final = b"assistant_key:"


def seal_context(operator_id: uuid.UUID) -> bytes:
    return CONTEXT_PREFIX + operator_id.bytes


class AesAssistantSealer(AssistantSealer):
    def __init__(self, key_hex: str | None) -> None:
        self._box = None if key_hex is None else AesSecretBox.from_hex(key_hex)

    @property
    def available(self) -> bool:
        return self._box is not None

    def seal(self, operator_id: uuid.UUID, secret: str) -> bytes:
        if self._box is None:
            raise SecretBoxUnavailableError
        return self._box.seal(secret.encode(), seal_context(operator_id))
