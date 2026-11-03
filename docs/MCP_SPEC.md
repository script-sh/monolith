# MCP - the transport agents use

**Written:** 2026-11-03. **Status: spec**, before review. **Governs:** `AGENT_PLATFORM.md` A5 (build order
line 10). **Builds on:** `OPERATORS_SPEC.md` (operators, keys, `InvokeCapability`, `CAPABILITIES`),
`SPEED_AND_SIGHT_SPEC.md` (processes, PgBouncer, telemetry), `DEPLOY_SPEC.md`. **Moved ahead of** A4.2 by
the owner on 2026-11-03: an agent should be able to read the fleet before it can propose anything.

`OPERATORS_SPEC.md` built the operator and the one pipeline every capability runs through, and left
it with no way in. This spec adds the way in: an MCP server, so Claude Desktop, Claude Code or any MCP
client connects with an operator key and gets the capabilities as tools - and nothing else.

## Amendments to `AGENT_PLATFORM.md`

| Plan | Here | Why |
|---|---|---|
| A5 after A4.2 | before it | Reads are useful on their own and test the whole path; proposals then arrive on a working transport |
| "the first capabilities" in A5 | none new: the four reads of A4.1 | `OPERATORS_SPEC.md` brought them forward |
| `mcp.` host / `/mcp` behind Traefik | `/mcp` on its own process and port; the Traefik route and host are added to `deploy/compose.prod.yml` | One path for every environment; the host is deployment configuration |

## Facts (verified, 2026-11-03)

- The official SDK `mcp` 2.3.0 provides a low-level `Server(name, on_list_tools=…, on_call_tool=…)`
  and `StreamableHTTPSessionManager(app, stateless=True, json_response=…, security_settings=…)` whose
  `handle_request` is an ASGI app run inside `manager.run()`. `TransportSecuritySettings` checks the
  `Host` and `Origin` headers against allow-lists (DNS rebinding protection on by default). A tool is
  `Tool(name, description, input_schema, output_schema, annotations)`; a result is
  `CallToolResult(content, structured_content, is_error)`.
- `InvokeCapability.execute(bearer, name, input) -> CallResult` (`application/capabilities/pipeline.py`)
  authenticates on every call, owns the transaction, and records every authenticated call;
  `CAPABILITIES` maps names to classes with `summary`, `risk`, `input_model`, `output_model`.
- `OperatorRepository.by_key` reads a key with its operator; the workspace must be live
  (`WorkspaceRepository.get`).
- Processes are separate entrypoints of one image (`app`, `app.worker`, `app.jobs`); `api` and `worker`
  use PgBouncer; OpenTelemetry is `core/telemetry.py`, on only with an endpoint.
- import-linter forbids `domain` and `application` to import `mcp` (`pyproject.toml`).

## Decisions

| # | Decision | Reason |
|---|---|---|
| **M1** | `python -m src.app.mcp` is its own process and compose service `mcp` (same image), uvicorn on `MCP_PORT` (default 8001), `MCP_WORKERS` processes, through PgBouncer like `api`. It serves `/mcp` (Streamable HTTP) and `/health` | G4: long-lived agent traffic never holds an API worker; replicas are independent |
| **M2** | **Stateless** (`stateless=True`) and JSON responses: every HTTP request is one JSON-RPC exchange, any replica serves any request, nothing is kept between requests | G4; `SPEED_AND_SIGHT_SPEC.md`: no correctness state in process memory |
| **M3** | Every request carries `Authorization: Bearer ssok_…`. An ASGI middleware checks it before the SDK sees the request - shape, key, operator not revoked, workspace live - and answers **`401` with no body detail** otherwise, for every method including `initialize` and `tools/list`. The checked key is handed to the handlers through a context variable; `tools/call` passes it to `InvokeCapability`, which authenticates again, live | Enumeration-blind like `/pull` tokens; the pipeline stays the one place that decides, the middleware only keeps strangers out of the protocol |
| **M4** | A **per-key limit** of `MCP_REQUESTS_PER_MINUTE` (default 300) in the middleware, keyed by the key's hash, **failing open** when Redis is down; over it `429` with `Retry-After` | `OPERATORS_SPEC.md` O21: refusals before the pipeline's own limit must be bounded somewhere; failing open because the pipeline's limit still fails closed for proposals |
| **M5** | `tools/list` returns exactly the capabilities this operator may call **now**: within its risk ceiling and allowlist. Each tool: `name`, `description` = the capability's summary and its risk class, `input_schema` / `output_schema` from the Pydantic models, `annotations.read_only_hint` true for `read`. A paused operator or a frozen workspace lists nothing | A model plans with what it sees; showing tools it will be refused invites loops. Calling a hidden one still goes through the pipeline and is refused there |
| **M6** | `tools/call` → `InvokeCapability.execute(key, name, arguments)`. `ok` → `CallToolResult(structured_content=output, content=[the output as JSON text])`. A refusal → `CallToolResult(is_error=True, structured_content={error}, content=[code: message])`: a tool error the model can read and act on, never a protocol error | MCP's own guidance: tool failures are results, so the model sees `out_of_scope` and re-plans |
| **M7** | Host and Origin checking from the SDK, with `MCP_ALLOWED_HOSTS` (default `localhost:*,127.0.0.1:*`) and `MCP_ALLOWED_ORIGINS` (default empty: browsers are not clients here) | DNS rebinding protection stays on in every environment |
| **M8** | Requests are bounded by the SDK at 4 MiB. The MCP process gets its own telemetry service name; the hook that strips queries and headers applies, so no key or argument is recorded | One trace id from a tool call through the pipeline (G25) without leaking a secret |
| **M9** | import-linter: `src.app.mcp` may import `src.app.application.capabilities` (the registry and the pipeline), `src.app.core` and the SDK, and **nothing** of `domain`, `infrastructure` or `presentation` directly | G4: the MCP surface reaches the core only through the registry, so it can move to its own repository later |
| **M10** | `docs/MCP_SETUP.md`: creating an operator, and connecting Claude Code (`claude mcp add --transport http …`) and Claude Desktop, with the header | The point of A5 is that somebody connects |

## Rollout and rollback

- No migration. A new compose service `mcp` (and its Traefik route in `deploy/compose.prod.yml`); the
  API and the worker are unchanged. Rolling back is stopping the service or rolling its image back.
- `deploy/deploy.sh` rolls `mcp` beside `api`.

## Out of scope

Change requests and propose capabilities (A4.2); MCP resources and prompts (tools only); OAuth for MCP;
stateful sessions, server-initiated notifications, sampling and elicitation; the operators page (A4.3).

## Tests that must exist

- **M3** with the real SDK client over HTTP: no header, a malformed key, a revoked key and a key of a
  deleted workspace each get `401` on `initialize`; a live key initializes.
- **M5** `tools/list` for a `read` operator with an allowlist of `get_machine` lists only `get_machine`,
  with its input schema and `read_only_hint`; a paused operator lists nothing.
- **M6** `tools/call list_machines` returns the machines in `structured_content`; `get_machine` of a
  machine outside the selector returns `is_error` with `out_of_scope` and the bound; an unlisted tool is
  refused by the pipeline, not answered.
- **M3** the key reaches the handler of the request that carried it: two keys calling at once each see
  their own machines.
- **M4** the request over the per-key limit gets `429` with `Retry-After`; with the limiter down requests
  pass.
- **M7** a request with a `Host` outside the allow-list is refused.
- **M9** import-linter fails if `src.app.mcp` imports `src.app.domain`.
