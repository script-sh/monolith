from __future__ import annotations

import json
import uuid
from contextlib import asynccontextmanager
from importlib.metadata import PackageNotFoundError, version
from typing import TYPE_CHECKING, Any, Final

import mcp_types as types
from dishka import Scope
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from src.app.application.capabilities.assistant import (
    MAX_MESSAGE_BYTES,
    AssistantModelGate,
    ModelRefusedError,
)
from src.app.application.capabilities.gate import Admission, CapabilityGate, input_schema
from src.app.application.capabilities.pipeline import InvokeCapability
from src.app.core import telemetry
from src.app.core.config.settings import Settings, get_settings
from src.app.core.di.container import make_container

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable

    from dishka import AsyncContainer
    from mcp.server.context import ServerRequestContext
    from starlette.requests import Request
    from starlette.types import ASGIApp, Receive, Send
    from starlette.types import Scope as AsgiScope

NAME: Final = "script.sh"
ADMISSION: Final = "admission"
SESSION_HEADER: Final = "x-assistant-session"
LEASE_HEADER: Final = "x-assistant-lease"
MAX_DEPTH: Final = 64


class Containers:
    def __init__(self) -> None:
        self._container: AsyncContainer | None = None

    def set(self, container: AsyncContainer | None) -> None:
        self._container = container

    def get(self) -> AsyncContainer:
        if self._container is None:
            raise RuntimeError("The MCP server is not running")
        return self._container


def _admission(ctx: ServerRequestContext[Any]) -> Admission:
    request = ctx.request
    admission = None if request is None else getattr(request.state, ADMISSION, None)
    if not isinstance(admission, Admission):
        raise PermissionError("unauthenticated")
    return admission


def _uuid_header(given: str | None) -> uuid.UUID | None:
    if given is None:
        return None
    try:
        return uuid.UUID(given.strip())
    except ValueError:
        return None


def _session_id(ctx: ServerRequestContext[Any]) -> uuid.UUID | None:
    request = ctx.request
    return None if request is None else _uuid_header(request.headers.get(SESSION_HEADER))


def _lease(ctx: ServerRequestContext[Any]) -> uuid.UUID | None:
    request = ctx.request
    return None if request is None else _uuid_header(request.headers.get(LEASE_HEADER))


def mcp_server(containers: Containers) -> Server[Any]:
    async def list_tools(
        ctx: ServerRequestContext[Any], _: types.PaginatedRequestParams | None
    ) -> types.ListToolsResult:
        admission = _admission(ctx)
        async with containers.get()(scope=Scope.REQUEST) as scope:
            views = await (await scope.get(CapabilityGate)).listable(
                admission, _session_id(ctx), _lease(ctx)
            )
        return types.ListToolsResult(
            tools=[
                types.Tool(
                    name=view.name,
                    description=view.description,
                    input_schema=view.input_schema,
                    output_schema=view.output_schema,
                    annotations=types.ToolAnnotations(read_only_hint=view.read_only),
                )
                for view in views
            ]
        )

    async def call_tool(
        ctx: ServerRequestContext[Any], params: types.CallToolRequestParams
    ) -> types.CallToolResult:
        admission = _admission(ctx)
        async with containers.get()(scope=Scope.REQUEST) as scope:
            result = await (await scope.get(InvokeCapability)).execute(
                admission.key,
                params.name,
                params.arguments or {},
                session_id=_session_id(ctx),
                lease_token=_lease(ctx),
            )
        if result.ok:
            return types.CallToolResult(
                content=[types.TextContent(text=json.dumps(result.output))],
                structured_content=result.output,
            )
        error = result.error or {"code": "failed", "message": "The call failed."}
        return types.CallToolResult(
            content=[types.TextContent(text=f"{error['code']}: {error['message']}")],
            structured_content={"error": error},
            is_error=True,
        )

    return Server(
        NAME,
        version=_version(),
        on_list_tools=list_tools,
        on_call_tool=call_tool,
        get_tool_input_schema=input_schema,
    )


def _version() -> str:
    try:
        return version("monolith")
    except PackageNotFoundError:
        return ""


def _bearer(scope: AsgiScope) -> str | None:
    for name, value in scope.get("headers", []):
        if name == b"authorization":
            kind, _, token = value.decode("latin-1").partition(" ")
            return token.strip() or None if kind.lower() == "bearer" else None
    return None


class BearerGate:
    def __init__(self, app: ASGIApp, containers: Containers, per_minute: int) -> None:
        self._app = app
        self._containers = containers
        self._per_minute = per_minute

    async def __call__(self, scope: AsgiScope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        async with self._containers.get()(scope=Scope.REQUEST) as request_scope:
            gate = await request_scope.get(CapabilityGate)
            admission = await gate.admit(_bearer(scope))
            wait = None if admission is None else await gate.throttle(admission, self._per_minute)
        if admission is None:
            await Response(status_code=401, headers={"WWW-Authenticate": "Bearer"})(
                scope, receive, send
            )
            return
        if wait is not None:
            await Response(status_code=429, headers={"Retry-After": str(wait)})(
                scope, receive, send
            )
            return
        scope.setdefault("state", {})[ADMISSION] = admission
        await self._app(scope, receive, send)


async def health(_: Request) -> JSONResponse:
    return JSONResponse({"status": "ok"})


GATEWAY_STATUS: Final = {
    "unauthenticated": 401,
    "operator_kind": 403,
    "session_required": 403,
    "workspace_frozen": 409,
    "operator_paused": 409,
    "session_cap": 409,
    "turn_message_missing": 409,
    "ai_budget_exceeded": 402,
    "ai_insufficient_funds": 402,
    "ai_cost_unknown": 402,
    "ai_allowance_spent": 402,
    "ai_person_limit_reached": 402,
    "ai_unassigned": 503,
    "ai_invalid_key": 503,
    "ai_provider_disabled": 503,
    "ai_providers_disabled": 503,
    "ai_allowance_unavailable": 503,
    "ai_provider_down": 503,
    "ai_rate_limited": 429,
    "rate_limited": 429,
    "invalid_request": 422,
    "invalid_body": 400,
    "request_too_large": 413,
}


def _refusal(refused: ModelRefusedError) -> Response:
    headers: dict[str, str] = {}
    if refused.retry_after is not None:
        headers["Retry-After"] = str(refused.retry_after)
    if refused.code == "unauthenticated":
        headers["WWW-Authenticate"] = "Bearer"
    return JSONResponse(
        {"error": {"code": refused.code, "message": refused.message}},
        status_code=GATEWAY_STATUS.get(refused.code, 500),
        headers=headers,
    )


async def _body(request: Request) -> object:
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > MAX_MESSAGE_BYTES:
        raise ModelRefusedError("request_too_large", "The request is over 2 MiB.")
    received = bytearray()
    async for chunk in request.stream():
        received.extend(chunk)
        if len(received) > MAX_MESSAGE_BYTES:
            raise ModelRefusedError("request_too_large", "The request is over 2 MiB.")
    try:
        parsed = json.loads(bytes(received))
    except RecursionError:
        raise ModelRefusedError("invalid_body", "The body is nested too deeply.") from None
    except ValueError:
        raise ModelRefusedError("invalid_request", "The body is not JSON.") from None
    if _depth(parsed) > MAX_DEPTH:
        raise ModelRefusedError("invalid_body", "The body is nested too deeply.")
    return parsed


def _depth(value: object) -> int:
    deepest = 0
    pending: list[tuple[object, int]] = [(value, 1)]
    while pending:
        item, level = pending.pop()
        if isinstance(item, dict):
            children: list[object] = list(item.values())
        elif isinstance(item, list):
            children = list(item)
        else:
            continue
        deepest = max(deepest, level)
        if deepest > MAX_DEPTH:
            return deepest
        pending.extend((child, level + 1) for child in children)
    return deepest


def gateway(containers: Containers) -> Callable[[Request], Awaitable[Response]]:
    async def handle(request: Request) -> Response:
        async with containers.get()(scope=Scope.REQUEST) as scope:
            model_gate = await scope.get(AssistantModelGate)
            try:
                admission = await model_gate.admit(
                    _bearer(request.scope),
                    _uuid_header(request.headers.get(SESSION_HEADER)),
                    _uuid_header(request.headers.get(LEASE_HEADER)),
                )
                reply = await model_gate.complete(admission, await _body(request))
            except ModelRefusedError as refused:
                return _refusal(refused)
        return JSONResponse(
            {
                "message": reply.message,
                "usage": {
                    "input_tokens": reply.input_tokens,
                    "output_tokens": reply.output_tokens,
                    "cost_usd": None if reply.cost_usd is None else float(reply.cost_usd),
                },
            }
        )

    return handle


def create(settings: Settings | None = None) -> ASGIApp:
    resolved = settings or get_settings()
    containers = Containers()
    manager = StreamableHTTPSessionManager(
        mcp_server(containers),
        stateless=True,
        json_response=True,
        security_settings=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=list(resolved.mcp.allowed_hosts),
            allowed_origins=list(resolved.mcp.allowed_origins),
        ),
    )

    @asynccontextmanager
    async def lifespan(_: Starlette) -> AsyncIterator[None]:
        container = make_container(resolved)
        containers.set(container)
        try:
            async with manager.run():
                yield
        finally:
            containers.set(None)
            await container.close()

    gated = BearerGate(manager.handle_request, containers, resolved.mcp.requests_per_minute)
    app = Starlette(
        routes=[
            Route("/health", health),
            Route("/mcp", gated),
            Route("/assistant/model", gateway(containers), methods=["POST"]),
        ],
        lifespan=lifespan,
    )
    provider = telemetry.tracing(telemetry.MCP, resolved.platform.otel_endpoint)
    if provider is None:
        return app
    telemetry.instrument(provider)
    return telemetry.instrument_asgi(app, provider)
