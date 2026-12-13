# Task queue, event bus and the worker

**Written:** 2026-11-01. **Status: built** 2026-11-01 (migration `b4e9d2c7a1f3`). **Governs:**
`AGENT_PLATFORM.md` A0.1 (G19, G20, G21). **Builds on:** `ANALYSIS_SPEC.md`, `NOTIFICATIONS_SPEC.md`,
`DEPLOY_SPEC.md`. **Amends:** `AGENT_PLATFORM.md` G24.4 (the read/write seam moves out of A0, TQ19).

Work that happens after a response lives in two places today: FastAPI `BackgroundTasks`, which a
restart loses, and one-shot cron containers, which run at most once a minute. A3 (jobs), A4 (change
requests) and the planner all need work that survives a restart, starts within a second, and runs
on more than one replica without running twice. This spec adds that, and moves the two existing
pieces of background work onto it.

## Facts (verified in the code, 2026-11-01)

- Analysis is scheduled with `BackgroundTasks` (`presentation/api/v1/background.py`, `analyze_later`)
  by the routers of create, fork, mint and restore (`routers/playbooks.py`) and retry
  (`routers/versions.py`); a restart loses it, and `analyze-pending` (cron, every 10 min,
  `deploy/crontab.example`) sweeps what was lost. `AnalyzeVersion.execute` is already idempotent:
  `claim` inserts-or-skips and locks the row with `SKIP LOCKED`, and only a `pending` analysis is
  worked on.
- Notifications are already an outbox: `Notifier.emit` writes `notification_deliveries` in the
  caller's transaction (N3); `deliver-notifications` (cron, every minute) claims due rows with
  `SKIP LOCKED` and retries at 1 m, 5 m, 30 m, 2 h, 12 h (`next_attempt`).
- `application/common/ports/event_publisher.py` and `infrastructure/messaging/event_publisher.py`
  exist and are **empty**.
- One `AsyncSession` per request (`RequestProvider.session`) behind `SqlAlchemyUnitOfWork`, which has
  only `commit` and `rollback`; one engine per process (`AppProvider.engine`).
- `domain/` and `application/` import no framework (`sqlalchemy`, `redis`, `httpx`, `openai`,
  `fastapi`, `dishka`, `pydantic_settings`: zero files) and nothing from `infrastructure` or
  `presentation`; from `core` they import only `core.errors` and (application) `core.logging`.
  Their third-party imports are `pydantic`, `yaml` and `bashlex`.
- `uuid.uuid7()` (Python 3.14) already makes playbook ids; Postgres 17 has no `uuidv7()`.
- `jobs` in compose is a one-shot container under the `jobs` profile; `deploy/deploy.sh` rolls
  `traefik api frontend`.

## Decisions

### The queue

| # | Decision | Reason |
|---|---|---|
| **TQ1** | A **task** is a Pydantic model with a `kind: ClassVar[str]` (`analysis.analyze`, `notifications.deliver` is *not* one - TQ12). Its payload is the model's JSON. A payload model may only **gain optional fields**; a breaking change is a new kind. `ai.refresh_catalog` is the one that relaxed a field: `workspace_id` became optional beside the new optional `organization_id`, exactly one of the two set (`ORGANIZATIONS_SPEC` r5 §8.5); a new worker reads every old task | Workers of two releases overlap during a rolling deploy and must read each other's payloads |
| **TQ2** | `TaskQueue.enqueue(task, *, dedupe_key=None, run_at=None)` writes into the **caller's unit of work**. Nothing is enqueued unless the change commits | G21: "the version exists but its analysis was lost" must be impossible, and so must "the analysis ran for a version that rolled back" |
| **TQ3** | Delivery is **at least once**; every handler is **idempotent**, and each kind has a test that runs it twice | Exactly-once without a broker costs more than it buys; both existing pieces of work are idempotent already |
| **TQ4** | A `dedupe_key` is unique among **queued** tasks of a kind: enqueueing a second is a no-op. A running task does not block a new queued one | Five "analyse version X" clicks are one task; but a request that arrives while the task runs may need the newer state, so it must not be swallowed |
| **TQ5** | **Claim by lease, not by lock**: a short transaction moves due tasks to `running` with `lease_until = now() + lease` and a fresh `lease_token`, then commits; the handler runs in its own transactions; a short transaction finishes it. The worker extends the lease every `lease / 3` while the handler runs | An analysis may take ~90 s calling a model; a lock held that long pins a connection - and, after A0.3, a PgBouncer slot |
| **TQ6** | Finishing, failing and extending are conditional on `state = 'running' AND lease_token = :token`; a worker whose lease was taken over changes nothing | A worker that stalled past its lease must not mark another worker's run done or failed |
| **TQ7** | Every time comparison uses the database's `now()`, never the worker's clock | Replicas' clocks drift; the queue must not depend on them agreeing |
| **TQ8** | Retries per kind: default **5 attempts**, waits 10 s, 1 m, 5 m, 30 m, then `dead`. A handler raising `PermanentTaskError`, a payload that fails its model, or an expired lease on the last attempt goes to `dead` at once | A transient failure is retried, a deterministic one is not retried four more times |
| **TQ9** | A worker claims **only the kinds it has handlers for** | A new kind enqueued by a newer API waits for a newer worker instead of dying in an older one |
| **TQ10** | An **expired lease** counts as a failed attempt (`last_error = 'lease expired'`) and follows TQ8 | A worker killed mid-task neither loses the task nor retries it forever |
| **TQ11** | Done tasks are deleted after **7 days**, dead ones after **30** (`prune-tasks`); each dead task is one `error` log line with its kind, id and last error. `python -m src.app.jobs tasks-dead` lists them, `tasks-retry <id>` requeues one with its attempts reset | Operational visibility without a UI yet; the table stays small because it is a queue, not a log |

### The two existing pieces of work

| # | Decision | Reason |
|---|---|---|
| **TQ12** | **Notifications keep their own outbox** (`notification_deliveries`, its retries, its per-channel record). Only the driver changes: `app.worker` runs `DeliverNotifications` when signalled and every 15 s; the cron line goes | The table already is a correct outbox with richer state than a generic task; moving its rows would lose that for nothing |
| **TQ13** | **Analysis becomes the task `analysis.analyze {version_id}`**, `dedupe_key = version_id`, enqueued by the use cases `CreatePlaybook`, `ForkPlaybook`, `MintVersion`, `RestoreVersion` and `RetryAnalysis` in their own transaction. The routers stop scheduling anything; `analyze_later` and `background.py` go. The handler calls the unchanged `AnalyzeVersion` | The use case knows a version was minted; the router only knew a response was sent |
| **TQ14** | `analyze-pending` stays **one release** as a safety net and is then removed with its cron line | A deployment upgrading mid-way may hold versions scheduled the old way |
| **TQ15** | Analysis has its own **concurrency cap of 2** per worker; the worker's total is `WORKER_CONCURRENCY` (default 4) | Model calls are slow and metered; they must not starve quick tasks |

### Signals

| # | Decision | Reason |
|---|---|---|
| **TQ16** | `EventBus` carries **signals without data**: `publish(signal)`, `wait(signals, timeout) -> bool`. Signals are a closed `StrEnum` in the application layer (`TASKS`, `NOTIFICATIONS` now). Adapter: Redis pub/sub on `scriptsh:signal:<name>`; in-memory for tests. A failed publish is logged and swallowed | G19: a signal is a hint. Whoever wakes reads the database, so a lost signal costs latency, never correctness |
| **TQ17** | `UnitOfWork.after_commit(callback)` runs callbacks **after** a successful commit, in order, once; a rollback discards them; a callback's exception is logged, never raised. Enqueueing a task and emitting a notification register their signal this way | A signal published before the commit wakes a worker that cannot yet see the row |
| **TQ18** | Without a signal the worker polls every **5 s** for tasks and **15 s** for notifications; with Redis down it keeps polling | The system degrades to slower, not to stopped |

### Scope

| # | Decision | Reason |
|---|---|---|
| **TQ19** | The read/write unit-of-work seam (`AGENT_PLATFORM.md` G24.4) is **not** in A0; it ships with the first read replica | Without a replica it is an unused type; with one, it brings replication lag, which must be decided per endpoint then. Repositories already take their session from DI, so it stays a one-PR change |
| **TQ20** | **import-linter** contracts in CI (`make lint`, the `check` job): `domain` imports nothing from `application`, `infrastructure`, `presentation`; `application` nothing from `infrastructure`, `presentation`, `core.di`, `core.config`; both no `sqlalchemy`, `redis`, `httpx`, `openai`, `fastapi`, `starlette`, `dishka`, `pydantic_settings`, `langchain*`, `langgraph*`, `mcp` | G20: the rule that makes adapters swappable becomes one the build checks |
| **TQ21** | The empty `event_publisher` port and adapter are deleted | An empty port reads as a promise nobody keeps |

## Model

```
tasks
  id            uuid pk              uuid7, made in the application
  kind          varchar(64)          not null
  payload       jsonb                not null
  state         varchar(16)          queued | running | done | dead
  attempts      int                  not null default 0   -- claims so far
  run_at        timestamptz          not null default now()
  lease_until   timestamptz          null
  lease_token   uuid                 null
  dedupe_key    varchar(200)         null
  workspace_id  uuid                 null   -- for fairness and metrics later; no foreign key
  last_error    varchar(2000)        null
  created_at    timestamptz          not null default now()
  finished_at   timestamptz          null

  ix_tasks_due        (run_at)       where state = 'queued'
  ix_tasks_leases     (lease_until)  where state = 'running'
  uq_tasks_dedupe     (kind, dedupe_key) where state = 'queued' and dedupe_key is not null
  ix_tasks_finished   (finished_at)  where state in ('done', 'dead')
  ck_tasks_state      state in ('queued', 'running', 'done', 'dead')
```

`workspace_id` has the type of `workspaces.id` (uuid); G22's "no foreign key across workspaces"
makes it a plain column.

**Claim** (one statement, in its own transaction):

```sql
UPDATE tasks SET state = 'running', attempts = attempts + 1,
       lease_until = now() + make_interval(secs => :lease), lease_token = :token
WHERE id IN (SELECT id FROM tasks
             WHERE state = 'queued' AND run_at <= now() AND kind = ANY(:kinds)
             ORDER BY run_at LIMIT :n FOR UPDATE SKIP LOCKED)
RETURNING *
```

**Reap** (each tick): running tasks with `lease_until < now()`, locked `SKIP LOCKED`, become
`queued` with the next wait or `dead` (TQ10). **Finish / fail / extend**: `UPDATE ... WHERE id = :id
AND state = 'running' AND lease_token = :token` (TQ6).

## Code

| Layer | Path | What |
|---|---|---|
| application | `common/ports/task_queue.py` | `Task` base, `TaskQueue` port (`enqueue`), `TaskPolicy(max_attempts, waits, lease, concurrency)`, `PermanentTaskError` |
| application | `common/ports/event_bus.py` | `Signal` enum, `EventBus` port |
| application | `common/ports/unit_of_work.py` | `after_commit` added |
| application | `common/tasks.py` | the handler protocol and the registry: `@task_handler(AnalyzeVersionTask, policy=...)`; unique kinds checked at import |
| application | `playbooks/tasks.py` | `AnalyzeVersionTask`, its handler |
| infrastructure | `queue/sqlalchemy_task_queue.py` | `enqueue` (insert, `ON CONFLICT` on `uq_tasks_dedupe` do nothing), registers `Signal.TASKS` after commit |
| infrastructure | `queue/task_store.py` | claim, reap, finish, fail, extend, prune, dead listing - the worker's side |
| infrastructure | `messaging/redis_event_bus.py`, `messaging/memory_event_bus.py` | the adapters |
| infrastructure | `persistence/sqlalchemy/unit_of_work.py` | `after_commit` |
| entrypoint | `src/app/worker/__main__.py` | the loop: a `REQUEST` scope per task, the concurrency caps, lease extension, reaping, the notifications driver, SIGTERM |
| entrypoint | `src/app/jobs/__main__.py` | `prune-tasks`, `tasks-dead`, `tasks-retry` |

Settings (`WorkerSettings`): `WORKER_CONCURRENCY=4`, `WORKER_POLL_SECONDS=5`,
`WORKER_NOTIFICATIONS_SECONDS=15`, `WORKER_SHUTDOWN_SECONDS=30`, `WORKER_DEFAULT_LEASE_SECONDS=60`.

**Shutdown.** SIGTERM stops claiming, waits up to `WORKER_SHUTDOWN_SECONDS` for running handlers,
then returns the rest to `queued` **without** counting the attempt (the worker gave up, the task did
not fail), and exits.

**Health.** The loop touches `/tmp/worker-alive` (tmpfs; the container is read-only) every tick; the
compose healthcheck fails when it is older than 60 s.

**Deploy.** A `worker` service in `docker-compose.yml` and `deploy/compose.prod.yml`, the API image
with `entrypoint: [python, -m, src.app.worker]`, the same secrets as `jobs` plus what analysis and
delivery need (generation key, SMTP, webhook settings), `restart: unless-stopped`, read-only, tmpfs
`/tmp`. `deploy.sh` pulls and starts it with the API. `deploy/crontab.example` loses
`deliver-notifications`, gains `prune-tasks` (daily), keeps `analyze-pending` for one release.

## As built

- Ports: `application/common/ports/{task_queue,event_bus,unit_of_work}.py`; the registry and
  `TaskPolicy` in `application/common/tasks.py`; `CommitSignals` (`application/common/signals.py`) is
  how a use case's adapter asks for a signal after its commit - the queue for `TASKS`, `Notifier` for
  `NOTIFICATIONS`.
- `CreatePlaybook`, `MintVersion` and `RetryAnalysis` enqueue; `ForkPlaybook` and `RestoreVersion`
  reach it through them. `background.py` is gone and the five routers schedule nothing.
- The worker is `src/app/worker/` (`runner.Worker`, `registry.task_registry`); `Worker.drain()` runs
  everything due, in order, and is what the e2e tests use instead of a running loop.
  `python -m src.app.worker --check` is the container's health check.
- The handler a registration names is resolved from a fresh `REQUEST` scope per task, so each task
  has its own session and unit of work.
- import-linter ignores imports under `TYPE_CHECKING` (`exclude_type_checking_imports`): two
  application modules name `core.config` settings types only for annotations.
- Mutation-checked: the lease token on settling, the attempt given back on shutdown, the reap
  boundary.

## Tests that must exist

Few, each at a way the queue is silently wrong. Integration tests run against the real Postgres
and Redis containers of the suite.

- **Rollback**: a task enqueued in a unit of work that rolls back is never claimed, and its signal is
  never published (TQ2, TQ17).
- **Signal after commit**: the `after_commit` callback observes the committed row from a second
  session; a callback that raises does not undo the commit or skip the next callback.
- **Two workers, one task**: two concurrent claims over one due task return it to exactly one.
- **Stale lease**: a worker whose lease expired and was reaped and re-claimed cannot finish, fail or
  extend the task; the second worker's outcome stands (TQ6).
- **Retries to death**: a handler that always raises is claimed exactly `max_attempts` times with the
  waits of TQ8 (measured with the database clock), then is `dead`; `PermanentTaskError` is `dead`
  after one.
- **Lease expiry boundary**: a task whose lease ends at `now()` is not reaped; one second later it
  is, and on the last attempt it is `dead`, not requeued (TQ10).
- **Dedupe**: a second enqueue with the same key while the first is queued is a no-op; while the
  first is running, it queues a second task (TQ4).
- **Unknown kind**: a worker without a handler for a kind never claims it (TQ9).
- **Shutdown**: a SIGTERM during a handler that outlives the grace period leaves the task `queued`
  with its attempts **unchanged**.
- **Idempotency**: `analysis.analyze` run twice for one version makes one analysis and one model
  call.
- **Signals are hints**: with an `EventBus` that drops every publish, a task still runs within the
  poll interval and a notification within its interval.
- **Analysis path**: minting a version enqueues exactly one `analysis.analyze` in the same
  transaction; the router no longer schedules anything (e2e, replacing the background-task path in
  `test_analysis_over_http.py`).
- **Layers**: import-linter fails on a deliberate `import sqlalchemy` in `application` (checked once
  by hand when the contracts are added, then left to CI).

## Out of scope

Job dispatch for machines (A3, the first new kind after this), the blob store (A0.2), the `/pull`
cache, PgBouncer and OpenTelemetry (A0.3), a queue UI, per-workspace fairness (the column exists),
priorities, scheduled recurring tasks inside the worker (cron stays the scheduler of sweeps), the
read/write seam (TQ19).

## Security gap S5 - fair claims (2026-11-27)

`TaskPolicy.fair` (default false) makes the worker claim that kind with `TaskStore.claim(..., fair=True)`:
the due rows are ranked within their `workspace_id` by `run_at` (`row_number()` in a CTE) and taken by
(rank, `run_at`), still `FOR UPDATE SKIP LOCKED` and `LIMIT`, so every workspace's oldest task goes before
any workspace's second. A null `workspace_id` is one more tenant. Only `analysis.analyze` is fair today
(a loop of mints used to queue its analyses ahead of everyone else's); the partial index
`ix_tasks_queued_by_workspace (kind, workspace_id, run_at) WHERE state = 'queued'` serves the ranking.
Test: `test_task_queue.py::test_a_fair_claim_takes_each_workspaces_oldest_before_a_floods_second`
(mutation-checked).
