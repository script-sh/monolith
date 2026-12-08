# MCP - the transport agents use

**Written:** 2026-11-03. **Status: built** 2026-11-03, approved by spec-critic on round 2 (round 1 rejected: a false import-linter
fact, M9 against M3-M5, tool listing as a second policy, an incomplete production deploy, tests on one
protocol era). **Governs:** `AGENT_PLATFORM.md` A5 (build order line 10). **Builds on:** `OPERATORS_SPEC.md`,
`SPEED_AND_SIGHT_SPEC.md`, `DEPLOY_SPEC.md`. **Moved ahead of** A4.2 by the owner on 2026-11-03.

`OPERATORS_SPEC.md` built the operator and the one pipeline every capability runs through, and left
it with no way in. This spec adds the way in: an MCP server, so Claude Desktop, Claude Code or any MCP
client connects with an operator key and gets the capabilities as tools - and nothing else.

## Amendments to `AGENT_PLATFORM.md`

| Plan | Here | Why |
|---|---|---|
| A5 after A4.2 | before it | Reads are useful on their own and test the whole path |
| "the first capabilities" in A5 | none new: A4.1's four reads | `OPERATORS_SPEC.md` brought them forward |
| "the MCP process lists exactly what the registry holds" (`:147`) | it lists what **this operator may call now**, decided by the pipeline's own predicate (M5) | A model plans with what it sees; showing tools it will be refused invites loops. The decision stays in one place |
| `mcp.` host | `mcp.${DOMAIN}` in production, `/mcp` on port 8001 locally | One path, the host is deployment |

## Facts (verified, 2026-11-03)

- The SDK `mcp` 2.3.0: a low-level `Server(name, on_list_tools=, on_call_tool=, get_tool_input_schema=)`
  (`lowlevel/server.py:308-331`); `StreamableHTTPSessionManager(app, stateless=, json_response=,
  security_settings=)` whose `handle_request` runs inside `run()` (`streamable_http_manager.py:86-97,
  184`). The SDK routes on `MCP-Protocol-Version`: handshake versions (e.g. `2025-11-25`, `initialize`)
  take the stateless path, `2026-07-28` (`server/discover`) the modern one (`:192-204`); its own client
  probes `server/discover` first (`client/_probe.py`). Handlers get the Starlette `Request` as
  `ctx.request` in both eras (`context.py:47`, `runner.py:314-336`).
- `TransportSecuritySettings` checks `Host` / `Origin` only when settings are passed; `host:*` patterns
  need a port (`transport_security.py:46-70`); a refused host is `421`. Bodies are capped at 4 MiB.
- `InvokeCapability.execute` owns each call (`pipeline.py`); its key check `_authenticate` and the
  ceiling and allowlist checks inside `_run` are **private** today.
- import-linter's "inner layers import no framework or driver" contract does **not** list `mcp` or
  `mcp_types` (`pyproject.toml:161-176`), though G20 asks for it.
- The image's `HEALTHCHECK` probes `127.0.0.1:8000/health` (`Dockerfile:42-43`); `worker` overrides
  it (`docker-compose.yml:244-249`). `deploy/deploy.sh:36-37` pulls and starts `traefik pgbouncer api
  worker frontend`; `compose.prod.yml` routes `api` by labels.
- `core/telemetry.py` instruments FastAPI apps only (`instrument_app`), with `API`, `WORKER`, `JOBS`
  service names. PgBouncer allows 200 client connections; each process's pool is 5 + 10 (SS8).

## Decisions

### The gate: what the transport may ask

| # | Decision | Reason |
|---|---|---|
| **M1** | A public **`CapabilityGate`** in `application/capabilities/gate.py`: `admit(bearer) -> Admission \| None` (shape, key, operator not revoked, workspace live - the check `InvokeCapability` already makes, moved here and used by both), `listable(admission) -> list[ToolView]`, `throttle(admission) -> int \| None` (the seconds to wait, or none), and the static `input_schema(name)`. `Admission` and `ToolView` (`name`, `description`, `read_only`, `input_schema`, `output_schema`) are plain data with no domain types | G4: the transport reaches the core through the capability package only; a public surface instead of private methods |
| **M2** | **One predicate decides** whether an operator may call a capability: `refusal(operator, frozen, cls) -> OperatorRefusedError \| None` (frozen, paused, unknown, ceiling, allowlist), in `pipeline.py`, used by `InvokeCapability._run` **and** `CapabilityGate.listable`. The transport renders `listable`'s answer and decides nothing | The "one pipeline / one policy" invariant: a listed tool is exactly a tool the pipeline would not refuse for those reasons |

### The process

| # | Decision | Reason |
|---|---|---|
| **M3** | `python -m src.app.mcp`: a **Starlette** app served by uvicorn on `MCP_PORT` (8001), `MCP_WORKERS` processes (default 2: 30 of PgBouncer's 200 clients), through PgBouncer. Routes: `/mcp` (Streamable HTTP) and `/health` (no auth). The dishka container is made in the lifespan around `manager.run()` and closed after it | G4: agent traffic never holds an API worker |
| **M4** | **Stateless, JSON responses** (`stateless=True, json_response=True`): any replica serves any request, nothing kept between requests | G4; SS10 |
| **M5** | A bearer middleware on `/mcp` only: `CapabilityGate.admit` in **its own request scope, closed before the request is forwarded** (no transaction held for the request). No admission → **`401`, `WWW-Authenticate: Bearer`, empty body**, the same answer for every failure and every method (`initialize`, `server/discover`, `tools/list`, `tools/call`). An admission is put in `scope["state"]["admission"]`; handlers read `ctx.request.state.admission` | Enumeration-blind like `/pull`; the SDK hands handlers the request in both eras, so no context variable is needed |
| **M6** | After admission, `CapabilityGate.throttle`: `MCP_REQUESTS_PER_MINUTE` (default **1200**, above the operator maximum of 600 plus protocol overhead) per key, Redis key `rl:mcp:key:<sha256 of the key>`, **failing open**; over it `429` with `Retry-After`. Invalid keys are refused before, unthrottled | O21 bounds pre-pipeline refusals; the pipeline's own limit stays the one that fails closed for proposals |
| **M7** | `tools/list` → `CapabilityGate.listable` in a request scope: `Tool(name, description = summary + risk class, input_schema, output_schema, annotations.read_only_hint)`; the hint is true for a `read` capability and for one that stores nothing whatever its risk class (`validate_steps`, `stores_nothing`), so an agent's client need not confirm a call that changes nothing. `get_tool_input_schema=` is the gate's static `input_schema(name)` | M2; the modern era validates call arguments against the schema, and a static lookup spares it an operator read per call |
| **M8** | `tools/call` → `InvokeCapability.execute(key, name, arguments)` in a request scope. `ok` → `CallToolResult(structured_content=output, content=[output as JSON text])`; a refusal → `CallToolResult(is_error=True, structured_content={error}, content=["code: message"])` - a tool error the model reads, never a protocol error | MCP's guidance: tool failures are results |
| **M9** | `TransportSecuritySettings` always passed: `MCP_ALLOWED_HOSTS` (default `localhost:*,127.0.0.1:*`; production sets the public host exactly, e.g. `mcp.example.com`) and `MCP_ALLOWED_ORIGINS` (default empty) | DNS rebinding protection on in every environment |
| **M10** | Telemetry: service name `MCP = "scriptsh-mcp"`; the Starlette app wrapped in OpenTelemetry's ASGI middleware with the same query-stripping hook as the API (`opentelemetry-instrumentation-asgi` declared as a dependency). The SDK's own span middleware stays (it records method, tool name and request id only). No header or argument is recorded | G25 without leaking a secret |

### Boundaries

| # | Decision | Reason |
|---|---|---|
| **M11** | import-linter: `mcp` and `mcp_types` join the "inner layers import no framework or driver" contract; a new contract **"The MCP transport reaches the core through capabilities only"**: `type = "forbidden"`, `source_modules = ["src.app.mcp"]`, `forbidden_modules = ["src.app.domain", "src.app.infrastructure", "src.app.presentation", "src.app.application.common", "src.app.application.operators", "src.app.application.fleet", "src.app.application.playbooks", "src.app.application.workspaces", "src.app.application.users", "src.app.application.machine_jobs", "src.app.application.jobs", "src.app.application.catalog"]` - every application package but `capabilities`, which a test checks against the directory, `allow_indirect_imports = "True"`. `src.app.mcp` imports `src.app.application.capabilities` (`gate`, `pipeline`), `src.app.core.di.container`, `src.app.core.config`, `src.app.core.logging`, `src.app.core.telemetry` and the SDK | G4 and G20 as checks the build runs; indirect imports are allowed because the container necessarily reaches everything |
| **M12** | `docs/MCP_SETUP.md`: create an operator, then connect Claude Code (`claude mcp add --transport http scriptsh <url>/mcp --header "Authorization: Bearer ssok_…"`) and Claude Desktop; that the per-key transport limit (M6) is above any operator's own | The point of A5 is that somebody connects |

## Rollout and rollback

- No migration.
- `docker-compose.yml`: service `mcp` - the API image, `entrypoint: [python, -m, src.app.mcp]`, the
  API's environment and secrets, `POSTGRES_HOST: pgbouncer`, `MCP_PORT`, `MCP_WORKERS`,
  `MCP_ALLOWED_HOSTS`, a `healthcheck` probing `http://127.0.0.1:8001/health` with an allowed Host, port
  `127.0.0.1:8001:8001`, depends on `migrator` and `pgbouncer`.
- `deploy/compose.prod.yml`: `mcp` with `image: ${API_IMAGE}`, `ports: !reset []`, the router
  `Host(mcp.${DOMAIN})` on `websecure` with TLS, `loadbalancer.server.port=8001`, and
  `MCP_ALLOWED_HOSTS: mcp.${DOMAIN}`.
- `deploy/deploy.sh:36-37` pull and start `mcp` too. The DNS record `mcp.${DOMAIN}` joins `DEPLOY_SPEC.md`.
- Rolling back: stop `mcp` or roll `API_IMAGE` back; nothing else changes.

## As built

- `application/capabilities/gate.py` (`CapabilityGate`, `Admission`, `ToolView`, `input_schema`);
  `pipeline.py` gained the public `authenticate` and `refusal`, which `_run` now calls; `src/app/mcp/app.py`
  (`create`, `BearerGate`, the handlers), `src/app/mcp/__main__.py` (uvicorn factory, `MCP_WORKERS`);
  `McpSettings`; `telemetry.MCP` and `instrument_asgi`.
- The tests run a real uvicorn server in a thread and the SDK `Client` with `mode="legacy"` and
  `mode="auto"`; 401, 421 and 429 are asserted with raw HTTP. The ceiling × allowlist test runs the
  real `InvokeCapability` against doubles.
- Mutation-checked: listing ignoring the predicate (13 tests fail), the transport limit failing
  closed, the host check off, a missing key let through.

## Out of scope

Change requests and propose capabilities (A4.2); MCP resources and prompts; OAuth for MCP; stateful
sessions, server notifications, sampling and elicitation; a per-IP limit on failed keys; the operators
page (A4.3).

## Tests that must exist

Every test of the transport runs **twice** over real HTTP: with the SDK `Client(mode="legacy")` (the
handshake era, `initialize`, the stateless path) and `Client(mode="auto")`, which probes
`server/discover` and lands on `2026-07-28`.

- **M5** no header, a malformed key, a revoked key and a key of a deleted workspace each get `401`
  with `WWW-Authenticate: Bearer` and no body on the first request of the era; a live key connects.
- **M2 / M7** for every combination of ceiling (`read`, `propose`, `act`) and allowlist (none, one
  name), a tool is listed exactly when `execute` does not refuse it with `risk_exceeded` or
  `not_allowed` (unit, against the gate and a double registry); over HTTP a `read` operator allowed
  `get_machine` lists only it, with its input schema and `read_only_hint`; a paused operator lists
  nothing.
- **M8** `tools/call list_machines` returns the machines in `structured_content`; `get_machine` outside
  the selector is `is_error` with `out_of_scope` and the bound; a tool not listed is refused by the
  pipeline.
- **M5** two keys of different operators calling at once each get their own machines.
- **M6** the request over the per-key limit gets `429` with `Retry-After`; with the limiter down it
  passes.
- **M9** a `Host` outside the allow-list gets `421`.
- **M10** with an in-memory span exporter, no span attribute contains the key or a call's arguments.
- **M11** the forbidden list equals every package under `src/app/application/` but `capabilities`;
  import-linter fails if `src.app.mcp` imports `src.app.domain` directly, and if anything in
  `domain` or `application` imports `mcp`.
