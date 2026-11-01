# Agent platform - operators, MCP and the planner

**Written:** 2026-11-01. **Status: plan**, settled with the owner in one grilling session (27
decisions below). Each stage gets its own `*_SPEC.md` before code, written from this plan.
**Governs:** `AGENT_WAVE.md` A3-A5, the planner after them, and the foundation (A0) they stand on.
**Amends:** `AI_PROVIDERS_PLAN.md` (P6, P7, the open questions - see "Providers"), `AGENT_WAVE.md`
(adds A0, moves the planner into scope). **Builds on:** `FLEET_SPEC.md`, `FOUR_EYES_SPEC.md`,
`ROLLBACK_SPEC.md`, `DRIFT_SPEC.md`, `RUN_REPORT_SPEC.md`, `NOTIFICATIONS_SPEC.md`, `POLICIES_SPEC.md`.

## Why

`AGENT_WAVE.md` says what the product becomes: a control plane through which an AI changes servers
without ever holding a shell. This plan says how it is built so that it can keep growing:

- **one place to add a feature for agents** - a capability is one class, and the MCP surface, the
  authorisation, the limits and the audit follow from it;
- **control lives on the principal, not on the model** - whatever the agent is (Claude Desktop, a
  customer's own LangGraph, our planner), the same scopes, limits, budget and kill switch bound it;
- **state lives in Postgres, everything else is a hint** - Redis, the event bus and every cache may
  be lost or swapped without losing or corrupting data, which is what makes adapters replaceable and
  data migratable.

## The shape

```
                         people (web UI, REST /api/v1)                 any MCP client
                                    |                                 (Claude, GPT, a customer's agent)
                                    v                                          |  Bearer ssok_...
  +------------------+   +---------------------+                      +--------v---------+
  | scriptsh agent   |-->| app  (FastAPI)       |                      | app.mcp          |
  | on each server   |   | REST, /pull, /agent  |                      | Streamable HTTP  |
  | long-polls jobs, |   +----------+----------+                      +--------+---------+
  | reports per step |              |                                          |
  +------------------+              |        application layer                 |
                                    +----> use cases <---- capability registry <+
                                    |          |                               ^
  +------------------+              |          v                               |  MCP over the network,
  | app.worker       |<-- TaskQueue |   domain (pure)                          |  its own ssok_ key
  | queued work:     |   (outbox)   |                                          |
  | analysis, jobs,  |              v                                 +--------+---------+
  | notifications,   |   Postgres (state)  Redis (hints)  BlobStore   | app.planner      |
  | planner wake-ups |   via ports only    via ports only (by hash)   | LangGraph, BYOK  |
  +------------------+                                                | model, LangSmith |
                                                                      +------------------+
  app.jobs - cron sweeps only (prune, purge, scan)
```

Six processes, one repository, one image with different entrypoints: `app` (API), `app.mcp`,
`app.worker`, `app.planner`, `app.jobs`, and the Go `scriptsh agent` on servers. Each has its own
container, health check, replica count and failure domain - the operational properties of
microservices - without a second contract: the MCP process calls the same use cases in process.

### The life of one change

1. An **operator** (any agent with a key) reads the fleet and its facts, drafts steps and checks them
   with `validate_steps` - the same gate as everything else.
2. It opens a **change request**: steps (in the CAS), the playbook it changes or creates, targets (a
   machine list or a selector, inside its scope), a rationale. The gate runs again; the result is
   stored on the request.
3. A **person** with manage approves or rejects it. Approval mints the version through the unchanged
   mint path (gate, denylist, analysis, four-eyes), then **dispatches jobs** to the target machines.
4. Each `scriptsh agent` long-polls, claims its job, runs the signed script and reports **per step**.
5. The results reach the operator (`get_change_request`), the audit trail and the notifications. The
   planner, if it opened the request, is woken from its checkpoint.
6. Any of it can be undone: a rollback is another change request (`propose_rollback`).

## Settled decisions

### Shape

| # | Decision | Why |
|---|---|---|
| **G1** | "The agent" is the platform's own AI agent, the **planner**. `scriptsh agent` (the daemon on servers) changes only as far as A3 needs | Two different things share the word; this plan is about the AI side |
| **G2** | One design for all of it, built in stages, one PR per piece: **A0 -> A3 -> A4 -> A5 -> providers 1-3 -> planner** (G27) | Change requests address machines (A3); the MCP surface needs principals (A4); the planner needs the MCP surface and a way to pay for itself |
| **G3** | **One capability registry** (`application/capabilities/`): a capability is one class - name, description, Pydantic input and output, risk class, required scope. MCP tools, authorisation, limits and audit are derived from it | A feature for agents is one class, as a module is one `CATALOG` entry (D13) |
| **G4** | MCP is its **own process and container**, `python -m app.mcp`, Streamable HTTP in **stateless** mode, calling the registry in process. It reaches the core only through the registry's public interface (an import-linter contract), so it can move to its own repository later without a rewrite | One contract instead of a REST twin; long-lived MCP streams never hold API workers; any replica serves any request |
| **G5** | MCP clients authenticate with an **operator key** (`ssok_...`) as a bearer token. OAuth 2.1 later; a token obtained through it still carries the **operator's** rights, never a person's | An agent must never inherit an admin's right to approve |
| **G6** | Naming: the AI principal is an **operator** (`operators`, `operator_keys`, `ssok_`); our own agent is the **planner** (UI: "AI agent"); the daemon keeps `scriptsh agent` and `/api/v1/agent/*` | `ai_*` is taken by providers and usage, `assistant` is a chat role, `copilot` a trademark; the daemon's paths are a public contract |
| **G7** | The planner is a **strict MCP client**: its own process, its own operator key, `/mcp` over the network; import-linter forbids it `app.domain` and `app.application` | It can do nothing an external agent cannot, and everything it can do, they can |

### Change requests and risk

| # | Decision | Why |
|---|---|---|
| **G8** | An operator proposes a **change request**, never a version. A version is minted **only when a person approves**; then jobs go out. A rejected or withdrawn request never becomes a version | D1: a generated version nobody read is what the product exists to prevent |
| **G9** | Risk classes: `read` free; `propose` free within limits (a rollback and a drift check are proposals or reads, not acts); `act` only inside an **approved** change request and only on its machines (retry a failed machine, cancel a queued job). A drift **check** job needs no approval: it changes nothing (`DRIFT_SPEC.md`). An operator never approves anything | Nothing an agent proposes runs until a person says so |
| **G13** | Who decided is **polymorphic**: `decided_by = person:<id> \| policy:<id>`. Auto-approval policies are **not built** in this wave; the column makes them a later feature, not a migration of meaning. G9 holds: a rule a person wrote approves, never the operator | "Let it roll out to `env=dev` on its own" will be asked; the foundation costs one column now |

### Control of an operator

| # | Decision | Why |
|---|---|---|
| **G12** | Five axes, all on the operator, set by admins and owners: **what** (risk ceiling `read`/`propose`/`act` + an optional capability allowlist), **where** (a machine selector, a playbook list, max machines per request), **how much** (calls per minute, open change requests, jobs per day, and for the planner a budget), **stop** (pause an operator, revoke a key, **freeze every operator** of a workspace - which also cancels their unclaimed jobs), **see** (every call in `operator_events`, the activity log, notifications). A call outside its bounds answers a **typed** refusal naming the bound | A model retries a bare 403 forever; told "outside selector `env=staging`" it re-plans |

### MCP and the planner runtime

| # | Decision | Why |
|---|---|---|
| **G10** | The planner is built on **LangChain / LangGraph**; **LangSmith** traces it | Provider integrations and a durable graph runtime are not ours to write; the agent will grow |
| **G16** | LangChain is the **one provider layer**: `ModelClients` (P6) returns a `BaseChatModel` for any purpose. The planner uses it first; generate, explain and analyze move onto it one PR at a time, the planner does not wait for them | BYOK, budgets and metering then work the same everywhere, and P7's own Anthropic adapter is no longer written |
| **G17** | The planner's tools come from our `/mcp` through `langchain-mcp-adapters`; its state is a **Postgres checkpointer** in its own schema `planner`; waiting for approval is a LangGraph `interrupt()` woken by an event, so a session may wait a day holding no process and no money. Sessions are **stored server-side** (`planner_sessions`) - deliberately unlike refine-chat C2, because an agent's work is long, asynchronous and audited. Hard limits per session: graph steps, tokens, dollars | Durable, resumable, bounded |
| **G18** | LangSmith is on by deployment settings (`LANGSMITH_API_KEY` as a secret file, one project). For workspace data, traces are **masked by default**: structure, timings, tokens, cost and errors go out, inputs and outputs do not. Full traces only when a workspace admin opts in (an activity event). **Our tables** (`ai_usage`, `operator_events`) are the source of truth for money and audit, never LangSmith | P15: fleet facts go nowhere by default; a third-party SaaS is somewhere |

### Money

| # | Decision | Why |
|---|---|---|
| **G14** | The planner runs on **BYOK only**: the workspace's own OpenRouter, Anthropic or OpenAI key (P1-P3), topped up at the provider by the customer. A `funding` abstraction (`byok(provider) \| platform_credits`) is in the model from the start so platform credits are a later variant, not a rewrite. The platform key's fallback (P4) serves only the cheap purposes. External MCP agents never spend our models | Reselling tokens means billing, tax and running a negative balance; pricing is out of the wave |
| **G15** | **Empty balance**: checked before a call (our budget, P12, and the provider's remaining credit where it says - OpenRouter's `GET /api/v1/key`); provider failures mapped to `insufficient_funds`, `invalid_key`, `rate_limited` (backoff), `provider_down`, the provider's own text never shown (D10). A session that hits one **pauses** at its checkpoint (`paused: insufficient_funds`), the workspace is notified, and **Resume** continues where it stopped. The provider is marked `unfunded`/`invalid` and starts no session until a connection test (P10) passes. Because the model only **proposes**, running out of money mid-session can never leave a server half-changed | A paid dependency failing must be a state, not a crash |

### Data and infrastructure

| # | Decision | Why |
|---|---|---|
| **G19** | **State lives in Postgres; Redis, the bus and caches are hints.** A lost signal or an empty cache makes the system slower, never wrong: every waiter re-reads the database on wake and on timeout | What makes every adapter swappable without risking data |
| **G20** | Three new ports: **`EventBus`** (wake-up signals: a job queued for a machine, a change request decided, a job finished), **`TaskQueue`** (durable work), **`BlobStore`** (large immutable bytes, addressed by hash). Adapters today: Redis pub/sub, a Postgres outbox with `SKIP LOCKED` claims (the notifications pattern), a Postgres table. Later: NATS/Kafka/RabbitMQ, S3/MinIO - behind the same ports. **import-linter** in CI forbids `domain` and `application` to import `redis`, `sqlalchemy`, `langchain*`, `httpx`, `mcp` | The port-and-adapter rule becomes something a machine checks |
| **G21** | Work is enqueued **in the transaction of the change** and run by **`python -m app.worker`**: version analysis (replacing `BackgroundTasks` and, once drained, the `analyze-pending` sweep), notification delivery, A3 job dispatch, planner wake-ups. Retries with backoff, a dead-letter state, idempotency keys. `app.jobs` keeps only cron sweeps | "The version exists but its analysis was lost" becomes impossible |
| **G22** | Rules for **every new table**: UUIDv7 primary keys; `workspace_id` on every tenant row and no foreign key across workspaces; append-only logs (`operator_events`, job results, `ai_usage`) **partitioned by month**, so pruning drops a partition and old months can be shipped elsewhere; JSONB documents carry `schema: N`; migrations go **expand -> backfill -> contract**, never breaking the running code. Existing `bigserial` tables stay as they are | Merge, shard (Citus) or move one large tenant to its own database without key collisions or a rewrite |
| **G23** | **BlobStore, content-addressed**: machine **facts** become a blob keyed by `facts_hash` (the machine row keeps the hash and a short summary - os, arch, kernel - for filtering); **compiled scripts** become a blob keyed by their existing `content_hash`; later, A3 job logs. Moving to S3 is copying by hash and switching the adapter, and the hash verifies every copy | Identical servers share one facts document and a heartbeat stops rewriting 2 MiB of TOAST; identical scripts are stored once |
| **G24** | Speed now: (1) a **byte cache for `/pull`** - a version is immutable, so its script is cached forever (in-process LRU, then Redis); access, approval, holds and limits are still evaluated live on every request; (2) **PgBouncer** (transaction pooling, psycopg `prepare_threshold=None`) and several uvicorn workers; (3) the A3 **long-poll holds no database connection** - it waits on `EventBus` with a timeout, then runs one indexed query; (4) a **read/write seam** in the session factory - **moved out of A0** to ship with the first read replica (`TASK_QUEUE_SPEC.md` TQ19) | The hot path is the pull and the poll; six processes without a pooler exhaust `max_connections` |
| **G25** | **OpenTelemetry** traces and metrics in every Python process, OTLP exporter chosen by settings; one trace id from an MCP call through the use case, the queue and the job a machine reports. LangSmith stays the LLM-level view inside the planner | Five processes without a shared trace id cannot be debugged |
| **G26** | **Not now**: Kafka/NATS, S3, ClickHouse, Kubernetes, sharding. Only their seams (G20, G22). An adapter is added when a measured limit is reached | Seams are cheap, running infrastructure is not |
| **G27** | **A0, the foundation, ships before A3** - see the build order | A3 is the first consumer of the bus, the queue and the poll |

## The capability registry

The extension seam of the whole plan. A capability is a use case with a contract an agent can read:

```python
class RiskClass(StrEnum):
    READ = "read"
    PROPOSE = "propose"
    ACT = "act"


class Capability[In: BaseModel, Out: BaseModel](Protocol):
    name: ClassVar[str]
    summary: ClassVar[str]
    risk: ClassVar[RiskClass]
    input_model: ClassVar[type[In]]
    output_model: ClassVar[type[Out]]

    async def __call__(self, caller: OperatorPrincipal, request: In) -> Out: ...
```

- **Registration** is one decorator in the capability's module; `CAPABILITIES` is built at import,
  names are unique (a test), and the MCP process lists exactly what the registry holds.
- **Invocation** always goes through one pipeline, never a capability directly:
  `authenticate key -> load operator (live, every call) -> frozen? paused? -> risk ceiling and
  allowlist -> rate limit -> validate input -> execute in a unit of work -> validate output ->
  record operator_events`. Scope checks that depend on the input (the selector, the playbook list,
  max machines) are done by the capability through one policy function, `assert_operator_can(...)`,
  next to `assert_can` - the "one authorisation policy" invariant of `CLAUDE.md` extended, not
  bypassed.
- **Errors** are typed and stable: `out_of_scope{bound}`, `rate_limited{retry_after}`,
  `operator_paused`, `workspace_frozen`, `not_found`, `conflict{reason}`, `gate_failed{findings}`.
  MCP returns them as tool errors with the code and a sentence a model can act on.
- **Principal**: `Principal` becomes a union of the existing person principal and an
  `OperatorPrincipal(operator_id, workspace_id, scope)`. An operator never satisfies `MANAGE` or
  `OWN`; the existing approval endpoints keep asking for a person.
- **Adding a capability** = one class + its input/output models + one entry in the spec's table + one
  edge-case test. The MCP tool, its JSON Schema, authorisation, limits and audit come for free.

### First capabilities

| Stage | `read` | `propose` | `act` |
|---|---|---|---|
| A5 | `list_machines(selector?, status?)`, `get_machine(id)` (facts), `list_playbooks`, `get_playbook`, `get_version` (steps, targets, approval), `list_modules` (the catalog), `get_runs(version)`, `get_drift(machine?, version?)`, `get_change_request(id)` (state, per-machine, per-step results) | `validate_steps(steps, targets)`, `open_change_request(...)`, `revise_change_request(id, ...)` (while pending; supersedes), `withdraw_change_request(id)`, `propose_rollback(playbook, to_version, targets)`, `request_drift_check(selector \| machines, version)` | `retry_failed(change_request, machines?)`, `cancel_jobs(change_request)` |

Later additions are rows here, not new mechanisms (vulnerabilities, compile targets, explain).

## A0 - Foundation

Nothing user-visible; everything after it relies on it. Three PRs.

**A0.1 Ports, the worker, the rules.**
- `EventBus` - `publish(topic, key)`, `wait(topic, key, timeout) -> bool`; a signal carries no data
  (G19). Redis pub/sub adapter; an in-memory one for tests.
- `TaskQueue` - `enqueue(kind, payload, *, dedupe_key, run_at)` bound to the current unit of work;
  `task_queue` table (uuidv7, kind, payload jsonb, state `queued|running|done|dead`, attempts,
  run_at, lease_until, last_error, dedupe_key unique while live); the worker claims with `FOR UPDATE
  SKIP LOCKED`, extends a lease, retries at 10 s, 1 m, 5 m, 30 m, then `dead`. Handlers register by
  kind, like capabilities.
- `python -m app.worker` with a health endpoint and graceful shutdown (finish or release the lease).
- Version analysis moves from `BackgroundTasks` to the queue; `analyze-pending` stays one release
  as a safety net, then goes. Notification delivery keeps its own outbox and is driven by the worker
  instead of cron.
- import-linter contracts (G7, G20) and a CI step.
- Specified in `TASK_QUEUE_SPEC.md`.

**A0.2 Blobs.**
- `BlobStore` - `put(bytes) -> sha256`, `get(hash)`, `exists(hash)`; `blobs(hash pk, size, bytes,
  created_at)`; reference-counted deletion is not needed yet (nothing deletes).
- Facts: expand (`machines.facts_hash`, summary columns) -> backfill -> contract (drop
  `machines.facts`). Heartbeat with an unchanged hash writes no blob.
- Compiled scripts: expand (`compiled_scripts.blob_hash`) -> backfill from `script` -> read from the
  blob -> contract. `/pull` bytes and ETag stay identical (a test compares them before and after).

**A0.3 Speed and sight.**
- `/pull` byte cache keyed by `(version_id, compiler_version)` - in-process LRU with a size cap, then
  Redis; filled after the access checks, never instead of them.
- PgBouncer in `docker-compose.yml` and `deploy/compose.prod.yml`, the API on it with
  `prepare_threshold=None`; `uvicorn --workers` from settings.
- OpenTelemetry for FastAPI, SQLAlchemy, Redis, httpx and the worker; OTLP endpoint from settings,
  off when unset.

## A3 - Command channel

**Model.** `jobs(id uuidv7, workspace_id, machine_id, kind apply|check, version_id,
change_request_id?, requested_by person|operator|policy, state, attempt, lease_until, created_at,
claimed_at, finished_at, exit_code, summary)`, states `queued -> claimed -> running -> succeeded |
failed | cancelled | expired`; `job_step_results(job_id, step_index, status ok|changed|drift|unchecked|
failed, duration_ms, message)` partitioned by month (G22); the job's log is a blob (G23).

**Dispatch.** A target is a machine list or a selector, **expanded once at dispatch** into one job
per machine (the set is recorded; a machine enrolled later is not silently included). At most one
non-final job per machine and playbook; a newer one supersedes a queued older one. A job not claimed
within its TTL (default 1 h) is `expired`; a machine offline (`E9`) at dispatch is still queued.

**Agent protocol** (machine credential, `FLEET_SPEC.md` E3):
- `GET /api/v1/agent/jobs/next?wait=30` - long-poll (G24.3); answers `200 {job}` with a lease or
  `204` at the timeout; one outstanding poll per machine.
- `POST /api/v1/agent/jobs/{id}/start`, `.../steps` (batched per-step results), `.../finish {exit_code,
  log_hash}`; a lease not extended expires the job back to `queued` once, then `failed`.
- The agent verifies the minisign signature before running (as today) and runs `apply` as the pull
  does, `check` with `SCRIPTSH_CHECK=1`. Per-step status needs the script to say which step changed:
  the progress lines of `RUN_REPORT_SPEC.md` gain a machine-readable status line (a compiler bump),
  which is also A6's "changed/unchanged per step".

**People first.** A3 ships with a person path - "Apply to machines" and "Check drift" on a version
(manage) - so the channel is useful and tested before any operator exists.

**CLI.** `scriptsh agent run` adds the job poll beside its pull loop; a machine without a credential
keeps working as before.

## A4 - Operators and change requests

**Operators.** `operators(id, workspace_id, name, kind external|planner, state active|paused|revoked,
risk_ceiling, capability_allowlist?, selector?, playbook_ids?, max_machines, limits jsonb,
created_by, created_at)`, `operator_keys(id, operator_id, hash, prefix, created_at, last_used_at,
revoked_at)` - `ssok_` + 43 url-safe characters, sha256, shown once (`ACCESS_TOKENS_SPEC.md` T1-T2);
at most 20 operators per workspace. Admins and owners manage them; every change is a
`workspace_events` row. `workspace_policies.operators_frozen` is the freeze (G12).

**Change requests.** `change_requests(id uuidv7, workspace_id, operator_id, playbook_id?,
new_playbook jsonb?, base_version_id?, steps manifest (CAS hashes + contexts), targets jsonb,
expanded_machines, rationale, gate_result jsonb, state pending|approved|rejected|withdrawn|superseded,
decided_by, decided_at, reason, version_id?, created_at)`. `base_version_id` makes a stale request
visible: if the playbook moved on since, approval asks the person to re-check (`409
change_request_stale`). Approval mints through `MintVersion` / `CreatePlaybook` in the same
transaction and enqueues the dispatch (G21).

**Notifications.** `change_request.opened`, `.decided`, `.finished` through the existing outbox.

**Frontend.** Workspace settings -> **Operators** (create, key once, the five axes, pause, revoke,
freeze all); **Change requests** inbox (diff against the base version, gate result, targets,
approve / reject); a request's page with per-machine and per-step results.

## A5 - MCP server

- `python -m app.mcp` on the official Python `mcp` SDK, Streamable HTTP, stateless, mounted at
  `mcp.` host / `/mcp` behind Traefik; its own container, health check and replicas (G4).
- Tools are generated from the registry: name, description (the capability's summary plus its risk
  class), input JSON Schema from the Pydantic model, output as structured content.
- Auth: `Authorization: Bearer ssok_...` on every request; an unknown or revoked key is `401` with no
  detail (enumeration-blind, like `/pull` tokens).
- Rate limits per key in Redis, **failing open for reads and closed for propose/act**.
- A docs page and a snippet for Claude Desktop / Claude Code / any MCP client.

## Providers (amendments to `AI_PROVIDERS_PLAN.md`)

- **P6 is LangChain** (G16): `ModelClients.for_(workspace, purpose) -> BaseChatModel`; usage and cost
  are read from the model's `usage_metadata` by one callback that writes `ai_usage`.
- **P7 is dropped**: `langchain-anthropic` replaces our own adapter.
- **Funding** (G14): `ai_providers` gains the `funding` notion; only `byok` exists now.
- **Balance** (G15): a pre-flight check, typed provider errors, provider status
  `ok|unfunded|invalid|down`.
- **The plan's open questions, answered for the planner**: no free tier on the platform key for the
  `agent` purpose; whether the cheap purposes keep a free tier stays the operator's choice (P4).
- Build steps 1-3 (providers, resolution, metering and budgets) come **before** the planner; step 4
  (model catalogue) may follow it; step 5 (Anthropic adapter) is gone.

## The planner

- `python -m app.planner`: a LangGraph graph per session - **plan** (read the fleet and the request)
  -> **tool loop** (MCP tools, bounded) -> **propose** (`open_change_request`) -> **wait**
  (`interrupt()`) -> **observe** (results per machine and step) -> **report** or **revise**.
- It is an operator of kind `planner` with its own key per workspace, created when the workspace
  enables the planner, under the same five axes as any other.
- `planner_sessions(id, workspace_id, started_by, operator_id, state running|waiting|paused|done|
  failed|cancelled, pause_reason?, title, limits, spent_tokens, spent_usd, created_at, updated_at)`
  and `planner_messages` (partitioned); the graph state in the `planner` schema.
- Wake-ups are queue tasks (G21) on `change_request.decided`, `change_request.finished`, provider
  `ok` again, or a person's message; a woken session resumes from its checkpoint on any replica.
- The UI: an **AI agent** page per workspace - sessions, a chat streamed over SSE, the change
  requests it opened inline, Pause / Resume / Cancel, spend so far.

## Build order

Each line is one PR; backend, frontend and CLI ship together where a stage touches them, each from
its own spec.

| # | PR | Repos |
|---|---|---|
| 1 | **A0.1** ports `EventBus` / `TaskQueue`, `app.worker`, analysis on the queue, notifications driven by the worker, import-linter (`TASK_QUEUE_SPEC.md`) | monolith |
| 2 | **A0.2** `BlobStore`, facts and compiled scripts moved to blobs | monolith |
| 3 | **A0.3** `/pull` byte cache, PgBouncer, uvicorn workers, OpenTelemetry | monolith |
| 4 | **A3.1** jobs, dispatch, the agent protocol, per-step status line (compiler bump), person path | monolith |
| 5 | **A3.2** `scriptsh agent` job poll | cli |
| 6 | **A3.3** Apply / Check drift on a version, job results | frontend |
| 7 | **A4.1** operators, keys, `OperatorPrincipal`, `assert_operator_can`, the registry and its pipeline, freeze | monolith |
| 8 | **A4.2** change requests, approval -> mint -> dispatch, notifications | monolith |
| 9 | **A4.3** Operators settings, change-request inbox and page | frontend |
| 10 | **A5** `app.mcp`, the first capabilities, the connection docs | monolith |
| 11 | **Providers 1-3** on LangChain: providers, resolution, metering, budgets, balance | monolith + frontend |
| 12 | **Planner.1** graph, checkpointer, sessions, wake-ups, LangSmith with masking | monolith |
| 13 | **Planner.2** the AI agent page | frontend |
| later | generate / explain / analyze onto LangChain, one PR each; model catalogue; OAuth for MCP; auto-approval policies; A6 | |

## Tests that must exist

Few, each aimed at a way the code can be silently wrong.

- **Queue**: a task enqueued in a transaction that rolls back never runs; two workers never run one
  task; a worker killed mid-task releases it once its lease expires, and a task past its last retry
  is `dead`, not retried forever.
- **Bus is a hint**: with the `EventBus` adapter dropping every signal, a long-poll still delivers its
  job at the timeout, and a waiting planner session still wakes on the next sweep.
- **Blobs**: `/pull` bytes and ETag of every existing version are identical before and after A0.2;
  two machines with identical facts store one blob.
- **Pull cache**: a revoked version, a rejected one, a newly denied IP and a spent `max_pulls` are
  refused with the script already in the cache.
- **Jobs**: a selector is expanded once - a machine enrolled after dispatch gets no job; a lease that
  lapses requeues once, then fails; a second poll from the same machine does not claim a second job.
- **Operator bounds**: an operator with ceiling `propose` cannot call an `act` capability; a request
  whose targets fall partly outside its selector is refused whole, naming the bound; freezing the
  workspace cancels queued jobs and refuses the next call; a paused operator's key is refused on
  the very next call, not after a cache expiry.
- **Approval**: an operator key cannot reach any approval endpoint; approving a stale request is
  `409`; a rejected request leaves no version; approval under four-eyes produces a version that
  still waits for its own approval rule (see open questions).
- **Isolation**: import-linter fails the build when the planner imports `app.application`.
- **Money**: a call over budget is refused before a request leaves; a provider `402` pauses the
  session at its checkpoint and Resume continues from the same step, not from the start.
- **LangSmith masking**: a masked trace carries no facts, steps or prompt text.

## Open questions for the specs

Settled direction, details to be decided in the stage's own spec:

- **A3**: job TTL and lease lengths; whether `apply` jobs on one machine across playbooks are
  serialised; how long job logs are kept; the exact status line the compiler emits.
- **A4**: four-eyes and change requests - an operator is not a person, so does one human approval
  satisfy four-eyes (the operator was the first pair of eyes) or does the minted version still need a
  second admin? Whether an operator may open a request that **creates** a playbook, or only change
  existing ones; per-operator limits' defaults.
- **A5**: whether to expose MCP resources (machine facts) and prompts in addition to tools.
- **Providers**: whether personal workspaces may add providers (the plan's second open question).
- **Planner**: the default per-session limits; whether a person can hand a session to another member.

## Out of scope

Platform credits and pricing, auto-approval policies (only their column), OAuth for MCP, Kafka /
NATS / S3 / ClickHouse adapters, Kubernetes, sharding, Windows, a hosted runtime for customers'
agents (they run their own and connect over MCP).
