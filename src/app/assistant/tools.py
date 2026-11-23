from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final, Protocol

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

if TYPE_CHECKING:
    import uuid
    from collections.abc import AsyncIterator

SESSION_HEADER: Final = "X-Assistant-Session"
LEASE_HEADER: Final = "X-Assistant-Lease"
MCP_PATH: Final = "/mcp"
UNAVAILABLE: Final = "tools_unavailable"
MAX_ERRORS: Final = 20


@dataclass(frozen=True, slots=True)
class ToolSpec:
    name: str
    description: str
    input_schema: dict[str, Any]
    output_schema: dict[str, Any] | None


@dataclass(frozen=True, slots=True)
class ToolResult:
    ok: bool
    output: dict[str, Any] | None
    code: str | None = None
    message: str | None = None
    errors: list[Any] | None = None


class Tools(Protocol):
    async def listing(self) -> list[ToolSpec]: ...

    async def call(self, name: str, arguments: dict[str, Any]) -> ToolResult: ...


class McpTools:
    def __init__(self, client: Client, timeout: float) -> None:
        self._client = client
        self._timeout = timeout

    async def listing(self) -> list[ToolSpec]:
        async with asyncio.timeout(self._timeout):
            listed = await self._client.list_tools()
        return [
            ToolSpec(tool.name, tool.description or "", dict(tool.input_schema), tool.output_schema)
            for tool in listed.tools
        ]

    async def call(self, name: str, arguments: dict[str, Any]) -> ToolResult:
        try:
            async with asyncio.timeout(self._timeout):
                result = await self._client.call_tool(name, arguments)
        except Exception:
            return ToolResult(False, None, UNAVAILABLE, "The tool server did not answer.")
        content = result.structured_content
        if not result.is_error:
            return ToolResult(True, content if isinstance(content, dict) else {})
        error = content.get("error") if isinstance(content, dict) else None
        if isinstance(error, dict):
            details = error.get("errors")
            return ToolResult(
                False,
                None,
                str(error.get("code", "failed")),
                str(error.get("message", "")),
                details[:MAX_ERRORS] if isinstance(details, list) else None,
            )
        return ToolResult(False, None, "failed", "The call failed.")


@contextlib.asynccontextmanager
async def open_tools(
    base_url: str, key: str, session_id: uuid.UUID, lease_token: uuid.UUID, timeout: float
) -> AsyncIterator[McpTools]:
    async with (
        httpx2.AsyncClient(
            headers={
                "Authorization": f"Bearer {key}",
                SESSION_HEADER: str(session_id),
                LEASE_HEADER: str(lease_token),
            },
            timeout=timeout,
        ) as http,
        Client(
            streamable_http_client(base_url.rstrip("/") + MCP_PATH, http_client=http), mode="auto"
        ) as client,
    ):
        yield McpTools(client, timeout)
