# Operators - AI agents as principals, the capability registry

**Written:** 2026-11-03. **Status: spec**, before review. **Governs:** `AGENT_PLATFORM.md` A4.1 (build
order line 7: operators, keys, `OperatorPrincipal`, `assert_operator_can`, the registry and its
pipeline, freeze). **Builds on:** `ACCESS_TOKENS_SPEC.md` (T1-T2: secrets shown once, sha256 stored),
`MACHINES_SPEC.md` (machine tokens), `FLEET_SPEC.md` (selectors), `POLICIES_SPEC.md` (activity log),
`COMMAND_CHANNEL_SPEC.md`. **Followed by:** A4.2 (change requests), A5 (the MCP transport).

An AI agent that changes servers must never hold a shell, and must never borrow a person's rights.
This spec gives it its own identity - an **operator**, with keys, bounds an admin sets and an audit of
every call - and the one place a feature for agents is added: a **capability**, invoked only through
one pipeline that authenticates, bounds, limits, validates and records. Nothing here lets an agent
change anything yet: the first capabilities read. Proposing (change requests) is A4.2; the network
surface an agent talks to (MCP) is A5.

## Facts (verified in the code, 2026-11-03)

- Person endpoints authenticate only a JWT access token (`presentation/api/v1/dependencies/auth.py`,
  `get_current_user` decodes it with `TokenService.decode_access`); `Principal` (`access_policy.py`)
  is a user with roles read per request, and `assert_can` is the one check every person path uses.
- Secrets follow one pattern: a prefix plus `secrets.token_urlsafe(32)`, sha256 hex stored, the first
  12 characters kept for display (`domain/users/entities/api_token.py`: `sspat_`; machine tokens
  `ssmt_`, machine credentials `ssmc_`).
- `workspace_policies` holds a workspace's policy (`denylist`, `analysis_gate`, `four_eyes`), read
  through `WorkspacePolicyRepository.get`; admin changes land in `workspace_events` in the same
  transaction through `ActivityLog.record` (P11), kept a year (`prune-activity`).
- `RateLimiter.consume(key, limit, window_seconds)` is atomic in Redis and raises
  `RateLimiterUnavailableError` when the cache is down; each caller decides open or closed.
- No table is partitioned yet; `AGENT_PLATFORM.md` G22 requires append-only logs partitioned by month.
- `Fleet.browse` filters machines by `Selector` (JSONB `@>`); `MachineQuery` carries it.

## Decisions

### The operator

| # | Decision | Reason |
|---|---|---|
| **O1** | `operators(id uuid v7, workspace_id, name, state active\|paused\|revoked, risk_ceiling read\|propose\|act, capabilities text[] null, selector jsonb null, playbook_ids uuid[] null, limits jsonb, created_by_user_id, created_at, updated_at, revoked_at)`. `name` 1-100 characters, unique among the workspace's live operators. At most **20** live operators per workspace (`409 operator_limit`) | G12's five axes, on the operator, where an admin sets them; `workspace_id` on the row (G22) |
| **O2** | The axes in A4.1: **what** - `risk_ceiling` (default `read`) and an optional allowlist of capability names (null = every capability up to the ceiling); **where** - an optional `selector` (`role=web,env=prod`) and an optional list of playbooks (null = all of the workspace's); **how much** - `limits = {schema: 1, calls_per_minute}` (1-600, default 60); **stop** - pause, revoke, freeze (O7); **see** - `operator_events` (O10). Limits for change requests and jobs arrive with A4.2 as new keys of `limits` | Store only what something enforces; a bound shown to an admin that nothing checks is a lie |
| **O3** | Only **external** operators are created in A4.1; the planner's kind arrives with the planner | A column whose second value nothing produces is a promise nobody keeps |
| **O4** | Managed by **admins and owners** (`MANAGE`), viewers and editors see nothing (`403`). Every change is a `workspace_events` row in the same transaction: `operator.created`, `.changed` (the fields that changed), `.paused`, `.resumed`, `.revoked`, `operator_key.created`, `operator_key.revoked`, `operators.frozen`, `operators.unfrozen` | Who gave an agent which rights is the audit question this wave exists to answer |

### Keys

| # | Decision | Reason |
|---|---|---|
| **O5** | `operator_keys(id uuid v7, operator_id ON DELETE CASCADE, hash char(64) unique, prefix, created_at, last_used_at, revoked_at)`. A key is `ssok_` + 43 url-safe characters, **shown once**, sha256 stored. At most **5** live keys per operator (`409 key_limit`); rotation is a new key, then revoking the old | `ACCESS_TOKENS_SPEC.md` T1-T2; two live keys make a rotation without downtime |
| **O6** | `last_used_at` is written at most once a minute per key (a conditional update) | A busy agent must not turn every read into a write |

### Stopping

| # | Decision | Reason |
|---|---|---|
| **O7** | `workspace_policies.operators_frozen` (boolean, default false), set by `PUT /workspaces/{id}/operators/frozen {frozen}` (manage). While frozen, every call of every operator of the workspace is refused `workspace_frozen`. A4.2 adds the cancelling of operator-requested queued jobs to it, when such jobs exist | G12's "freeze every operator" as one switch; jobs come from change requests, which do not exist yet |
| **O8** | `paused` refuses calls (`operator_paused`) and can be resumed; `revoked` is final, revokes every key, and frees the name. The operator row and its events stay | Pause is for "stop while I look", revoke for "this agent is gone" |
| **O9** | The operator and its key are **read live on every call**: no cache of either | G12: a paused operator's key is refused on the very next call, not after a cache expiry |

### The audit

| # | Decision | Reason |
|---|---|---|
| **O10** | `operator_events(id uuid v7, created_at, workspace_id, operator_id, key_id, capability, risk, outcome ok\|refused\|failed, code, duration_ms)`, **partitioned by month on `created_at`** (primary key `(id, created_at)`). Every call that authenticated is a row - including refusals; a call with no valid key writes nothing. **No input or output is stored** | G22's rule for append-only logs, first used here; inputs may carry fleet facts and steps (P15) - who called what, when, and how it ended is the audit |
| **O11** | `python -m src.app.jobs operator-events` (daily): creates the partitions of the current and the next two months, drops those whose whole month is older than **365 days**. The migration creates the current and the next two months | A missing partition would refuse the insert; a year, like `workspace_events` |

### The registry

| # | Decision | Reason |
|---|---|---|
| **O12** | A **capability** is one class in `application/capabilities/`: `name`, `summary`, `risk` (`RiskClass`), `input_model`, `output_model` (Pydantic, `extra="forbid"`), and `async __call__(caller: OperatorPrincipal, request) -> output`. `@capability` registers it into `CAPABILITIES` at import; a duplicate name fails at import; names are `snake_case` | G3: a feature for agents is one class |
| **O13** | `OperatorPrincipal(operator_id, workspace_id, key_id, risk_ceiling, capabilities, selector, playbook_ids)` - a type of its own, **not** a `Principal`. `assert_can` never accepts it, so an operator can satisfy no person permission, `MANAGE` and approval included | G9, G13: "an operator never approves anything" by construction, not by remembering a check |
| **O14** | Scope checks that depend on the input go through **`assert_operator_can(caller, *, playbook_id=None, machines=())`** in `access_policy.py`, beside `assert_can`: a playbook outside the operator's list, or a machine not carrying its selector, refuses the whole call `out_of_scope` naming the bound. Lists are **filtered** to the scope instead of refused | The "one authorisation policy" invariant, extended (`CLAUDE.md`); a model told "outside selector `env=staging`" re-plans, a model shown a smaller list needs nothing |
| **O15** | **One pipeline**, `InvokeCapability.execute(bearer, name, input) -> Result`, the only way a capability runs: (1) key - shape, hash lookup, key not revoked, operator not revoked, workspace live, else `unauthenticated` with no detail; (2) frozen; (3) paused; (4) capability exists (`unknown_capability`); (5) risk ceiling (`risk_exceeded{ceiling}`) and allowlist (`not_allowed`); (6) rate limit per operator per minute - **open for `read`, closed for `propose` / `act`** when the limiter is down; (7) input validation (`invalid_input{errors}`); (8) the capability, in the request's unit of work; (9) output validation (a failure is `failed`, logged, never shown); (10) the event row and the key's `last_used_at`, committed **also when the call was refused** | G3, G12, G19: the order is the contract - nothing reaches a capability unauthenticated, frozen, paused, above its ceiling, over its limit or with input its model refuses |
| **O16** | `Result = {ok: true, output} \| {ok: false, error: {code, message, bound?, retry_after?, errors?}}`, codes: `unauthenticated`, `workspace_frozen`, `operator_paused`, `unknown_capability`, `risk_exceeded`, `not_allowed`, `rate_limited`, `invalid_input`, `out_of_scope`, `not_found`, `conflict`, `failed`. The message is a sentence a model can act on; `failed` never carries an exception's text | A model retries a bare 403 forever (G12); D10: internal errors are not shown |

### First capabilities (read)

| Name | Input | Output |
|---|---|---|
| `list_machines` | `selector?`, `status?` (`online`/`offline`), `limit` ≤ 200 | machines within the operator's selector: id, name, labels, os, arch, online, last seen |
| `get_machine` | `machine_id` | the machine and its facts; `out_of_scope` outside the selector, `not_found` for none or another workspace's |
| `list_playbooks` | `limit` ≤ 200 | playbooks within the operator's list: id, title, current version id and number, targets |
| `get_playbook` | `playbook_id` | the playbook and its current version's steps; `out_of_scope` / `not_found` as above |

A revoked machine is never listed. A5 exposes exactly what `CAPABILITIES` holds.

### What people use

| Method | Path | Needs | Answers |
|---|---|---|---|
| `GET` | `/api/v1/workspaces/{id}/operators` | manage | `{items: [Operator], frozen}` |
| `POST` | `/api/v1/workspaces/{id}/operators` `{name, risk_ceiling?, capabilities?, selector?, playbook_ids?, limits?}` | manage | `201 {operator: Operator, key}` - the first key, shown once |
| `PATCH` | `/api/v1/operators/{id}` (the same fields) | manage | `Operator`; `409` when revoked |
| `POST` | `/api/v1/operators/{id}/pause` · `/resume` | manage | `Operator` |
| `DELETE` | `/api/v1/operators/{id}` | manage | `204` - revokes it and every key |
| `POST` | `/api/v1/operators/{id}/keys` | manage | `201 {key: OperatorKey, secret}` |
| `DELETE` | `/api/v1/operators/{id}/keys/{key_id}` | manage | `204` |
| `GET` | `/api/v1/operators/{id}/events?limit=&offset=` | manage | `{items: [OperatorEvent], total}`, newest first, the last 90 days |
| `PUT` | `/api/v1/workspaces/{id}/operators/frozen` `{frozen}` | manage | `204` |
| `GET` | `/api/v1/capabilities` | signed in | `[{name, summary, risk}]` - what an operator could be allowed |

`Operator = {id, name, state, risk_ceiling, capabilities, selector, playbook_ids, limits, created_by,
created_at, revoked_at, keys: [{id, prefix, created_at, last_used_at, revoked_at}]}`. A non-member
gets `403` (K7), an unknown id `404`. A playbook id outside the workspace in `playbook_ids` is `422`;
a capability name not in the registry is `422`.

**No HTTP path invokes a capability in A4.1.** The pipeline is exercised by its tests and gains its
transport in A5 (`python -m app.mcp`), which calls `InvokeCapability` and nothing else.

## Rollout and rollback

- One migration, additive: `operators`, `operator_keys`, `operator_events` (partitioned, three
  partitions), `workspace_policies.operators_frozen` (default false). The previous release never reads
  them.
- Rolling back is image first (`DEPLOY_SPEC.md`); the schema stays. While rolled back nothing creates
  partitions; the migration's three months cover a rollback of up to two months, and the job catches
  up on the roll forward.
- Downgrade drops the tables and the column: lossy (operators, keys and their audit are gone).
- `deploy/crontab.example` gains the `operator-events` line; `docs/openapi.json` and
  `FRONTEND_INTEGRATION.md` are updated.

## Out of scope

Change requests, operator limits on requests and jobs, cancelling operator jobs on freeze (A4.2); the
MCP transport and its rate limits per key (A5); the planner's kind and budget; OAuth for MCP;
auto-approval policies; the frontend (A4.3).

## Tests that must exist

- **O13** an `ssok_` key on a person endpoint - an approval, an operator's own management - is `401`;
  `assert_can` given an `OperatorPrincipal` is a type error (mypy) and refuses at run time.
- **O15 order** a paused operator calling an unknown capability gets `operator_paused`, not
  `unknown_capability`; a frozen workspace's operator above its ceiling gets `workspace_frozen`; a
  revoked key gets `unauthenticated` and writes no event.
- **O9** pausing an operator refuses its very next call, with no cache to expire.
- **O15 (5)** an operator with ceiling `read` calling a `propose` capability (a test double) gets
  `risk_exceeded`, and one with an allowlist calling another capability gets `not_allowed`.
- **O15 (6)** the limit refuses the call over `calls_per_minute` with `retry_after`; with the limiter
  down a `read` passes and a `propose` is refused.
- **O14** `list_machines` returns only machines carrying the operator's selector; `get_machine` of one
  outside it is `out_of_scope` naming the selector; another workspace's machine is `not_found`.
- **O10** a refused call writes an event with its code; no event row holds an input field.
- **O11** the job creates next month's partition and drops one older than 365 days, and an insert into
  a month with no partition is impossible to reach because the job runs ahead.
- **O12** two capabilities with one name fail at import; every registered capability's models forbid
  extra fields.
- **O1 / O5** the 21st operator and the 6th live key are `409`; a key is shown once and only its hash
  is stored.
