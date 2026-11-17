from __future__ import annotations

import asyncio
from typing import Final

RESPONSE: Final = (
    b"HTTP/1.1 200 OK\r\nContent-Length: 15\r\nContent-Type: application/json\r\n"
    b'Connection: close\r\n\r\n{"status":"ok"}'
)


async def _handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=2)
        writer.write(RESPONSE)
        await writer.drain()
    except TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, OSError:
        pass
    finally:
        writer.close()


async def serve_health(port: int) -> asyncio.Server:
    return await asyncio.start_server(_handle, host="0.0.0.0", port=port)
