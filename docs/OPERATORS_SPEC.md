# Operators - AI agents as principals, the capability registry

**Written:** 2026-11-03. **Status: built** 2026-11-03 (migration `b5d2e8f1c7a9`), approved by spec-critic on round 2 (round 1 rejected: who commits a refused
call, partitions under the runtime role, partitions against the metadata test, how a capability gets
its dependencies). **Governs:** `AGENT_PLATFORM.md` A4.1 (build order line 7: operators, keys,
`OperatorPrincipal`, `assert_operator_can`, the registry and its pipeline, freeze). **Builds on:**
`ACCESS_TOKENS_SPEC.md` (T1-T2), `MACHINES_SPEC.md`, `FLEET_SPEC.md` (selectors), `POLICIES_SPEC.md`
(activity log), `TASK_QUEUE_SPEC.md` (the explicit registry and its DI seam). **Followed by:** A4.2
(change requests), A5 (the MCP transport).

An AI agent that changes servers must never hold a shell, and must never borrow a person's rights.
This spec gives it its own identity - an **operator**, with keys, bounds an admin sets and an audit of
every call - and the one place a feature for agents is added: a **capability**, invoked only through
one pipeline that authenticates, bounds, limits, validates and records. Nothing here lets an agent
change anything yet: the first capabilities read. Proposing is A4.2; the network surface is A5.

## Amendments to `AGENT_PLATFORM.md`

| Plan | Here | Why |
|---|---|---|
| `operators(… kind external\|planner …)` | no `kind`; only external operators (O3) | Nothing produces a planner yet; the column is an additive default when it does |
| `max_machines`, limits on open change requests and jobs per day | only `calls_per_minute` (O2) | Nothing counts requests or jobs before A4.2; a bound shown to an admin that nothing checks is a lie |
| `Principal` becomes a union with `OperatorPrincipal` | a separate type, refused by `can()` (O13) | mypy then enforces G9 / G13 - an operator never satisfies a person permission - by construction |
| freeze cancels the operators' unclaimed jobs | refuses calls; cancelling arrives with A4.2 (O7) | `jobs` has no operator column; no operator job can exist yet |
| "the first capabilities" in A5 (build line 10) | four **read** capabilities here (O17) | The scope rules of O14 must be tested against real repositories, not doubles, before A4.2 builds proposals on them; A5 then adds only a transport |
| `conflict{reason}` | `conflict` with a `reason` field when there is one (O16) | Same shape, named |

## Facts (verified in the code, 2026-11-03)

- Person endpoints authenticate only a JWT access token (`dependencies/auth.py:38`); `assert_can`
  (`access_policy.py:63`) is the one check; `can()` calls `actor.role_in` (`:59`).
- Secrets: a prefix plus `secrets.token_urlsafe(32)`, sha256 stored, 12 characters shown
  (`api_token.py:19-25`).
- `workspace_policies` (`policy.py:79-83`) is saved by an upsert of the whole row
  (`policy_repository.py:73-87`). Admin changes land in `workspace_events` through
  `ActivityLog.record` in the same transaction (P11), kept 365 days.
- The runtime role is **DML only** (`docker/postgres-init/10-app-role.sh`): `api`, `worker` and
  `jobs` connect as `monolith_app`; only `migrator` connects as the schema owner, whose new tables
  get the runtime role's DML by default privileges.
- `test_the_migration_matches_the_models` compares the database with `Base.metadata`
  (`tests/integration/test_migrations.py:184-192`); no `include_object` exists.
- import-linter forbids `application` to import `dishka`, `core.di` or `infrastructure`
  (`pyproject.toml:146-173`); the task queue keeps an **explicit** list of task types
  (`worker/registry.py`) and the outer layer resolves handlers from the container.
- `SqlAlchemyUnitOfWork` has `commit` and `rollback` (`unit_of_work.py:21-32`); `Fleet` methods take a
  person `Principal` and commit themselves.

## Decisions

### The operator

| # | Decision | Reason |
|---|---|---|
| **O1** | `operators(id uuid v7, workspace_id → workspaces ON DELETE CASCADE, name, state active\|paused\|revoked, risk_ceiling read\|propose\|act, capabilities text[] null, selector jsonb null, playbook_ids uuid[] null, limits jsonb, created_by_user_id → users ON DELETE SET NULL, created_at, updated_at, revoked_at)`, `CHECK ((state = 'revoked') = (revoked_at IS NOT NULL))`. `name` 1-100 characters, unique among live operators **case-insensitively** (`uq_operators_live_name (workspace_id, lower(name)) WHERE revoked_at IS NULL`). At most **20** live operators per workspace | G12's five axes on the operator; `workspace_id` on the row (G22) |
| **O2** | Axes in A4.1: **what** - `risk_ceiling` (default `read`) and an optional allowlist of capability names (null = all up to the ceiling); **where** - an optional `selector` and an optional list of playbooks (null = all of the workspace's); **how much** - `limits = {schema: 1, calls_per_minute}` (1-600, default 60); **stop** - pause, revoke, freeze; **see** - `operator_events` | Store only what something enforces |
| **O3** | Only external operators exist | See Amendments |
| **O4** | Managed by admins and owners (`MANAGE`). Every change is a `workspace_events` row in its transaction: `operator.created`, `operator.changed` (each field that changed, a cleared one as `null`), `.paused`, `.resumed`, `.revoked`, `operator_key.created`, `operator_key.revoked`, `operators.frozen`, `operators.unfrozen` | Who gave an agent which rights is the audit question of this wave |
| **O5** | The 20-operator and 5-key caps are checked **after locking the workspace's row** (`SELECT … FOR UPDATE` on `workspaces`) in the creating transaction | A count-then-insert lets two concurrent creates both pass; the lock is one row, held for one insert |

### Keys

| # | Decision | Reason |
|---|---|---|
| **O6** | `operator_keys(id uuid v7, operator_id → operators ON DELETE CASCADE, hash char(64) unique, prefix, created_at, last_used_at, revoked_at)`. `ssok_` + 43 url-safe characters, **shown once**, sha256 stored. At most **5** live keys per operator; a key for a paused operator may be made, for a revoked one is `409 operator_revoked`. Rotation is a new key, then revoking the old | `ACCESS_TOKENS_SPEC.md` T1-T2 |
| **O7** | `last_used_at` is written at most once a minute per key (`… WHERE last_used_at IS NULL OR last_used_at < now() - interval '1 minute'`) | A busy agent must not turn every read into a write |

### Stopping

| # | Decision | Reason |
|---|---|---|
| **O8** | `workspace_policies.operators_frozen` (boolean, default false) is written **only** by its own upsert (`INSERT … ON CONFLICT (workspace_id) DO UPDATE SET operators_frozen = :frozen`), never by the policy's `save`, which neither reads nor writes it. The insert also sets `analysis_gate = 'off'`, the column without a server default, so a workspace with no policy row can be frozen | The policy's whole-row upsert would otherwise write a stale `false` back and silently unfreeze every operator |
| **O9** | `paused` refuses calls and can be resumed (`409 operator_not_paused` when it is not); `revoked` is final (`409 operator_revoked` on pause, resume, change or a new key), revokes every key and frees the name. The row and its events stay | Pause is "stop while I look", revoke "this agent is gone" |
| **O10** | The key, the operator and the freeze are **read live on every call**, no cache. A call that has passed the checks when a pause, revoke or freeze commits **finishes**; the next call is refused. A drift check's jobs are the exception that holds on: they stay unsigned until the worker re-checks them, so a pause before that cancels them (`COMMAND_CHANNEL_SPEC.md` C-S2) | G12: the next call, not after a cache expiry; a read in flight is harmless, and A4.2's writes re-check inside their own transaction |

### The audit

| # | Decision | Reason |
|---|---|---|
| **O11** | `operator_events(id uuid v7, created_at, workspace_id, operator_id, key_id, capability varchar(100), risk null, outcome ok\|refused\|failed, code varchar(40) null, duration_ms)`, `PARTITION BY RANGE (created_at)`, primary key `(id, created_at)`, index `(operator_id, created_at desc)`. **No foreign keys** (rows leave by partition, a deleted workspace's rows by the same drop) and **no input or output** is stored. Every call that authenticated is a row, refusals included; a capability name is truncated to 100 characters and `risk` is null for an unknown one | G22's rule for append-only logs; inputs may carry facts and steps (P15) |
| **O12** | Partitions are monthly, bounds in **UTC** (`FROM ('2026-11-01 00:00+00') TO ('2026-12-01 00:00+00')`), named `operator_events_YYYY_MM`. They are made and dropped by **`operator_events_maintain()`**, a `SECURITY DEFINER` function the migration creates, owned by the schema owner, `SET search_path = public`, `EXECUTE` revoked from `PUBLIC` and granted to the runtime role: it creates the current and the next two months if missing and drops partitions whose whole month ended more than **365 days** ago (database clock). `python -m src.app.jobs operator-events` (daily) only calls it; the migration calls it once. New partitions belong to the owner, so the default privileges give the runtime role its DML | The runtime role cannot create or drop tables, and must not be able to; one narrow function can, and nothing else |
| **O13** | There is **no default partition**. An event insert that finds no partition fails; the pipeline answers that call `failed` and rolls its work back (O15). With the job daily and two months ahead this needs two missed months | A default partition blocks creating the month it holds rows for; failing loudly beats silently piling rows nobody prunes |
| **O14** | Migrations and the metadata test ignore the partitions: `env.py`'s `include_object` (also used by `test_the_migration_matches_the_models`) skips tables named `operator_events_\d{4}_\d{2}`. The parent is a model with `postgresql_partition_by`, so its own DDL is still compared | The children are rows of the job's making, not of the model's |

### The registry

| # | Decision | Reason |
|---|---|---|
| **O15** | **The pipeline owns the transaction; a capability never commits.** `InvokeCapability.execute(bearer, name, input) -> Result`, in order: (1) key - shape, hash lookup, key and operator not revoked, workspace live, else `unauthenticated` and **nothing is written**; (2) frozen; (3) paused; (4) capability known; (5) ceiling and allowlist; (6) rate limit per operator per minute - **open for `read`, closed for `propose` / `act`** when the limiter is down (`rate_limited`, `retry_after` 10); (7) input validation; (8) the capability; (9) output validation. Then: on `ok`, the event and `last_used_at` are added and **one commit** makes the work and its record together; on any refusal or failure from step 2 on, **`rollback()` first**, then the event and `last_used_at`, then commit - so a capability that wrote rows and then refused leaves its record and none of its rows, and a database error inside it still leaves a `failed` event on a clean session. If recording the event itself fails (O13), the pipeline rolls back, logs it, and returns `failed` with no event row; it never retries the insert | One transaction per call that always ends with its audit row, never with half a capability's writes |
| **O16** | `Result = {ok: true, output} \| {ok: false, error: {code, message, bound?, reason?, retry_after?, errors?}}`, codes: `unauthenticated`, `workspace_frozen`, `operator_paused`, `unknown_capability`, `risk_exceeded`, `not_allowed`, `rate_limited`, `invalid_input`, `out_of_scope`, `not_found`, `conflict`, `failed`. The message is a sentence a model can act on; `failed` never carries an exception's text | A model retries a bare 403 forever (G12); D10 |
| **O17** | A capability is one class in `application/capabilities/`: `name`, `summary`, `risk`, `input_model`, `output_model` (Pydantic, `extra="forbid"`), `async __call__(caller, request) -> output`. **`CAPABILITIES` is an explicit list** in `application/capabilities/__init__.py` (no registration on import); a duplicate name fails at import. Capabilities call **repositories**, never the person-facing use cases (`Fleet` and the like take a `Principal`, check `assert_can` and commit) | The task queue's precedent: an explicit list cannot silently miss a module |
| **O18** | `CapabilityResolver` is a port in `application/common/ports/` (`resolve(cls) -> instance`), implemented in `core/di` on the **request** scope, so a capability shares the pipeline's session and unit of work. A test resolves every entry of `CAPABILITIES` from the real container | `application` may not import `dishka` or `core.di` |
| **O19** | `OperatorPrincipal(operator_id, workspace_id, key_id, risk_ceiling, capabilities, selector, playbook_ids)` is its own type. `can()` returns false for anything that is not a `Principal`, so `assert_can` given an operator raises `ForbiddenError`, never an `AttributeError` | G9, G13 by construction |
| **O20** | Scope goes through **`assert_operator_can(caller, *, workspace_id, playbook_id=None, machines=())`** beside `assert_can`: anything of another workspace is `not_found`; a playbook in the workspace but outside the operator's list, or any machine not carrying its selector, refuses the **whole** call `out_of_scope` naming the bound. Lists are filtered to the scope instead. A caller's own selector is **added** to the operator's; a key present in both with different values matches nothing | The "one authorisation policy" invariant extended; a playbook moved out of the workspace leaves the scope at once; an input selector can only narrow |
| **O21** | Refusals before the rate limit (frozen, paused, unknown, ceiling) are not throttled here; A5's per-key limit at the transport bounds them | The pipeline has no address to limit by; the transport does |

### First capabilities (read)

| Name | Input | Output |
|---|---|---|
| `list_machines` | `selector?`, `status?` (`online`/`offline`), `limit` ≤ 200 | the live machines within the scope: id, name, labels, os, arch, online, last seen |
| `get_machine` | `machine_id` | the machine and its facts |
| `list_playbooks` | `limit` ≤ 200 | the playbooks within the scope: id, title, current version id and number, targets |
| `get_playbook` | `playbook_id` | the playbook and its current version's steps |

### What people use

| Method | Path | Needs | Answers |
|---|---|---|---|
| `GET` | `/api/v1/workspaces/{id}/operators` | manage | `{items: [Operator], frozen}` |
| `POST` | `/api/v1/workspaces/{id}/operators` `{name, risk_ceiling?, capabilities?, selector?, playbook_ids?, limits?}` | manage | `201 {operator, secret}` - the first key, shown once |
| `PATCH` | `/api/v1/operators/{id}` (the same fields; an explicit `null` clears) | manage | `Operator` |
| `POST` | `/api/v1/operators/{id}/pause` · `/resume` | manage | `Operator` |
| `DELETE` | `/api/v1/operators/{id}` | manage | `204` - revokes it and every key |
| `POST` | `/api/v1/operators/{id}/keys` | manage | `201 {key, secret}` |
| `DELETE` | `/api/v1/operators/{id}/keys/{key_id}` | manage | `204` |
| `GET` | `/api/v1/operators/{id}/events?limit=&offset=` | manage | `{items: [OperatorEvent], total}`, newest first, the whole kept year |
| `PUT` | `/api/v1/workspaces/{id}/operators/frozen` `{frozen}` | manage | `204` |
| `GET` | `/api/v1/capabilities` | signed in | `[{name, summary, risk}]` |

| Answer | When |
|---|---|
| `403` | not an admin of the workspace (K7) |
| `404` | unknown operator or workspace; a key of another operator |
| `409 operator_limit` / `key_limit` | the 21st live operator / 6th live key |
| `409 operator_name_taken` | a live operator already has the name, any case |
| `409 operator_revoked` | pause, resume, change or a new key of a revoked operator |
| `409 operator_not_paused` | resume of an active operator |
| `422` | a playbook id outside the workspace, an unknown capability name, a bad selector, limits out of range |

Revoking a revoked key is `204` (idempotent). **No HTTP path invokes a capability in A4.1**: A5's
transport calls `InvokeCapability` and nothing else.

## Rollout and rollback

- One migration, additive: the tables, the function, `workspace_policies.operators_frozen`, and one
  call of the function. The previous release never reads them.
- `env.py` gains `include_object`; the metadata test uses it.
- Rollback goes image first (`DEPLOY_SPEC.md`); the schema stays. The previous release has no
  `operator-events` command, so its cron line fails harmlessly; the migration's three months cover two
  months rolled back.
- Downgrade drops the tables, the function and the column: lossy.
- `deploy/crontab.example` gains `operator-events`; `docs/openapi.json` and `FRONTEND_INTEGRATION.md`
  are updated.

## As built

- `domain/operators/` (the operator, keys, limits, events, the two ports, `OperatorRefusedError`),
  `application/capabilities/` (`base.py`, `reads.py`, `pipeline.py`, the explicit `CAPABILITIES`),
  `application/operators/use_cases.py` (`ManageOperators`), `routers/operators.py`,
  `core/di/operator_providers.py` (with `ContainerCapabilityResolver` over the request container),
  `persistence/sqlalchemy/partitions.py` (`include_object`).
- The migration grants `EXECUTE` on the function to the role named by `POSTGRES_USER` when that role
  exists and is not the migrating user; the tests create such a role and grant it the same way.
- Mutation-checked: recording a refusal without rolling back first, a limiter outage letting a
  proposal through, a pause ignored, an input selector overriding the operator's (caught only once a
  machine carrying the overriding label existed), `can()` accepting an operator.

## Out of scope

Change requests and their limits, cancelling operator jobs on freeze (A4.2); the MCP transport and
its per-key limits (A5); the planner and its budget; OAuth for MCP; auto-approval policies; the
frontend (A4.3).

## Tests that must exist

- **O19** an `ssok_` key on a person endpoint is `401`; `assert_can` given an `OperatorPrincipal` raises
  `ForbiddenError`.
- **O15 order** a paused operator calling an unknown capability gets `operator_paused`; a frozen
  workspace's operator above its ceiling gets `workspace_frozen`; a revoked key gets
  `unauthenticated` and writes no event.
- **O15 transaction** a capability double that inserts a row and then raises `out_of_scope` leaves no
  row and one `refused` event; one that raises a database error leaves a `failed` event.
- **O10** pausing an operator refuses its very next call.
- **O15 (5)** a `read` operator calling a `propose` double, and a `propose` operator calling an `act`
  double, get `risk_exceeded`; an allowlisted operator calling another capability gets `not_allowed`.
- **O15 (6)** the call over `calls_per_minute` gets `rate_limited` with `retry_after`; with the limiter
  down a `read` passes and a `propose` double is refused.
- **O20** `list_machines` returns only machines carrying the operator's selector, and an input selector
  `env=staging` against the operator's `env=prod` returns nothing; `get_machine` outside the selector
  is `out_of_scope` naming it; another workspace's machine is `not_found`; a playbook moved to another
  workspace is unlisted and `not_found`; `assert_operator_can(machines=[inside, outside])` refuses
  whole.
- **O11** a refused call writes an event with its code; no event column holds input.
- **O12, O13** a fixture applies `docker/postgres-init/10-app-role.sh`'s SQL to the test database and the job runs through a connection as that role, which a check shows cannot `CREATE TABLE`: the job leaves the current and next two months, a second run
  changes nothing, a partition whose month ended over a year ago is dropped; an event at 23:59:59 UTC
  on a month's last day and one at 00:00:00 UTC on the next land in their own partitions; with no partition for the current month a call returns `failed` and writes nothing.
- **O14** the metadata test passes with partitions present.
- **O17, O18** two capabilities with one name fail at import; every entry of `CAPABILITIES` resolves
  from the real container, and its models forbid extra fields.
- **O8** freezing a workspace with no policy row works; freezing, then saving the policy, leaves it frozen.
- **O5, O6** the 21st operator and the 6th live key are `409`, also when two creates race; a key is
  shown once and only its hash is stored.
