from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import pytest

from src.app.domain.assistant.errors import AudioUploadTimeoutError
from src.app.presentation.api.v1.routers import assistant

if TYPE_CHECKING:
    from collections.abc import AsyncIterator


class Trickle:
    def __init__(self, chunks: int, size: int, pause: float) -> None:
        self._chunks = chunks
        self._size = size
        self._pause = pause

    async def stream(self) -> AsyncIterator[bytes]:
        for _ in range(self._chunks):
            await asyncio.sleep(self._pause)
            yield b"x" * self._size


async def read(body: Trickle) -> int:
    received = 0
    async for chunk in assistant._chunks(body):  # type: ignore[arg-type]
        received += len(chunk)
    return received


async def test_an_upload_that_falls_behind_the_rate_after_the_grace_is_cut(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(assistant, "UPLOAD_GRACE_SECONDS", 0.2)
    monkeypatch.setattr(assistant, "MIN_UPLOAD_BYTES_PER_SECOND", 1000)

    assert await read(Trickle(5, 400, 0.05)) == 2000
    with pytest.raises(AudioUploadTimeoutError):
        await read(Trickle(50, 1, 0.05))
