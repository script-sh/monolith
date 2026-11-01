# Speed and sight - the pull byte cache, PgBouncer, API workers, OpenTelemetry

**Written:** 2026-11-02. **Status: built** in three PRs (the cache with SS6, SS9 and SS10; PgBouncer, SS5-SS8; OpenTelemetry, SS11-SS14). Not reviewed by spec-critic. **Governs:** `AGENT_PLATFORM.md` A0.3.
**Builds on:** `BLOB_STORE_SPEC.md` (scripts are blobs), `DEPLOY_SPEC.md`, `TASK_QUEUE_SPEC.md` (the
worker). **Amends:** `AGENT_PLATFORM.md` A0.3 in two places - the cache key (SS1) and the Redis tier
(SS3).

A3 puts every enrolled machine on a poll loop against `/pull`, and A4 and the planner add processes
that hold database connections. Before that load arrives, the API needs to serve a script without
reading its bytes from Postgres each time, to run more than one process, to share database
connections between processes, and to be observable. Nothing here changes the API, the schema or a
served byte.

## Facts (verified in the code, 2026-11-02)

- `PullScript.execute` runs every access check (IP rules, identity, `assert_can_pull`, approval)
  before `CompiledScriptRepository.get`, and the link checks (expiry, holds, counted pulls) after it;
  the body is `compiled.script` and the ETag is `content_hash`.
- Since A0.2 a script's bytes are the blob named by `compiled_scripts.content_hash`, read by a join
  in `CompiledScriptRepository.get`. Blobs never change; a version's revocation, limits and holds
  live on other rows that are read on every pull.
- `create_async_engine(settings.database.url, pool_pre_ping=True)`, one engine per process; psycopg 3
  with its default `prepare_threshold` (5), so a statement run five times becomes a server-side
  prepared statement.
- `PostgresAdvisoryLock` takes **session-level** `pg_try_advisory_lock` and never unlocks; it is
  released when the `jobs` container's connection closes. Used by `purge-accounts`, `prune-tokens`,
  `prune-pulls`, `prune-activity`. Migrations run `SET CONSTRAINTS ALL IMMEDIATE`.
- The API image starts `uvicorn src.app.main:app` with no `--workers`; the `api` service has
  `mem_limit: 512m`, `cpus: ${API_CPUS:-2}`. Uvicorn takes its worker count from `WEB_CONCURRENCY`
  when `--workers` is not given.
- `RedisCache` is built with `decode_responses=True` and stores `str`.
- No OpenTelemetry dependency exists. Outbound HTTP is `httpx.AsyncClient` in three adapters (OAuth,
  webhooks, OSV); the model providers use the `openai` SDK, which is built on httpx.

## Decisions

### The pull byte cache

| # | Decision | Reason |
|---|---|---|
| **SS1** | The cache holds **blob bytes keyed by their hash**, not `(version_id, compiler_version)` | A blob never changes, so an entry is never stale and nothing ever invalidates it. Everything that can change - revocation, limits, holds, approval, access - is on rows the pull still reads every time; only the bytes stop coming from Postgres |
| **SS2** | It is an in-process LRU with a byte cap, `PULL_CACHE_BYTES` (default 64 MiB per process); a blob larger than an eighth of the cap is never cached; `0` turns it off | Bounded memory per process whatever the traffic; one huge script cannot evict every other |
| **SS3** | **No Redis tier.** | A Redis `GET` of the bytes and a Postgres primary-key read of them are one round trip each over the same private network; the Redis tier would add a second copy of every hot script and a dependency to a path that has none today, for no measured gain. Revisited with load numbers |
| **SS4** | `CachedBlobStore` decorates the `BlobStore` port; `CompiledScriptRepository.get` reads the row, then its bytes through `BlobStore.get`, instead of joining `blobs` | The cache sits below every reader, so each keeps its own checks; the pull's order is unchanged - the bytes are fetched after the access checks, as today. Facts are not read through it: they are read on one page, never in a loop |

### Database connections

| # | Decision | Reason |
|---|---|---|
| **SS5** | A `pgbouncer` service in `pool_mode = transaction` sits between Postgres and the `api` and `worker` services. `jobs` and `migrator` keep connecting to `db` directly | `jobs` relies on session advisory locks, which transaction pooling would leave on a pooled server connection forever, so the job would never run again; migrations need one session for DDL and `SET CONSTRAINTS` |
| **SS6** | The engine passes `prepare_threshold=None` to psycopg, always | Server-side prepared statements belong to a server connection; under transaction pooling the next transaction may land on another and fail with "prepared statement does not exist". Turning them off costs a parse per statement and nothing else |
| **SS7** | `POSTGRES_HOST` is per service: `pgbouncer` for `api` and `worker`, `db` for `jobs` and `migrator`; PgBouncer authenticates the runtime role with the same secret file (`postgres_app_password`) and connects to `db` with it | One setting already chooses the host; no new code path decides whether a pooler is present |
| **SS8** | PgBouncer: `max_client_conn = 200`, `default_pool_size = 20`, `server_reset_query` unset (transaction mode needs none), a pinned image, read-only, its own health check | Each API process keeps SQLAlchemy's pool of 5 + 10; twenty server connections serve all of them because a transaction holds one only while it runs |

### API processes

| # | Decision | Reason |
|---|---|---|
| **SS9** | `WEB_CONCURRENCY` (default 2) sets the API's uvicorn workers; `api` gets `mem_limit: 768m` | Uvicorn already reads the variable; two processes use the two CPUs the service is given. Memory: two processes plus two caches (SS2) |
| **SS10** | Nothing in the API may rely on process-local state for correctness | Rate limits, throttles, quotas and the generation allowance are already in Redis; the LRU (SS2) is a cache of immutable bytes. A test lists the process-level singletons in DI and fails on a new one that is not a cache, a client or a configuration |

### OpenTelemetry

| # | Decision | Reason |
|---|---|---|
| **SS11** | Traces only, OTLP over HTTP. On when `OTEL_EXPORTER_OTLP_ENDPOINT` is set, otherwise nothing is installed. Instrumented: FastAPI, SQLAlchemy, Redis, httpx; the worker opens one span per task (`task.kind`, `task.id`) | A trace across the API, the database and the queue is what A3's "why was this job slow" needs; metrics and logs keep their current path |
| **SS12** | `service.name` is `scriptsh-api`, `scriptsh-worker` or `scriptsh-jobs` | Three processes, three services in the trace view |
| **SS13** | No request or response headers, no bodies, no SQL parameters, no Redis arguments are recorded; an incoming URL is recorded as its path without the query string, and an outgoing one as its origin only | Tokens travel in headers, secrets in bodies, and an email or a code can sit in a SQL parameter, a Redis key or a query string. An outgoing URL can carry its secret in the path - a chat webhook's is exactly that - so not even the path goes into a trace |
| **SS14** | The SDK, the exporter and the instrumentations are dependencies of the image; setup lives in `src/app/core/telemetry.py`, called once by each entry point | The layers keep their contract: `core` already holds logging, and nothing in `domain` or `application` imports OpenTelemetry |

## Rollout

No schema change: a normal `deploy.sh`. The pull cache, `prepare_threshold=None` and the workers ship
in one PR; PgBouncer in a second; OpenTelemetry in a third, each independently revertible.

## Tests that must exist

- **Bytes from the cache**: a second pull of the same version issues no statement that reads `blobs`
  (statement capture), and serves the same body and ETag.
- **Checks still run**: a version revoked after a warm pull answers `410`, and a deny rule added
  after it answers the plain `404` - the cache never answers instead of a check.
- **The cap**: a store with a small cap evicts the least recently used blob and never holds one
  larger than an eighth of the cap (unit).
- **No prepared statements**: the engine's dialect connect arguments carry `prepare_threshold=None`.
- **Who goes through the pooler**: `docker-compose.yml` routes `api` and `worker` to `pgbouncer` and
  `jobs` and `migrator` to `db` (a test reads the file).
- **Process-local state**: the SS10 guard.
- **Telemetry off**: with no endpoint, no tracer provider is installed.
- **Telemetry on, nothing private**: with an in-memory exporter, one request carrying an
  `Authorization` header and a query string, and one SQL statement with a parameter, produce spans
  that contain none of the three.

## As built

- PgBouncer is `edoburu/pgbouncer:v1.24.1-p1`, pinned by digest. Its entrypoint writes the config
  from environment variables, so `/etc/pgbouncer` is a tmpfs owned by uid 70 and the password is read
  from the secret file by a `sh -c` wrapper rather than passed in the environment of the compose file.
  `api` and `worker` wait for its health check; `deploy.sh` pulls and starts it.
- Verified on the local stack: twenty pulls of one version through PgBouncer answered 200 with
  identical bytes, the API log held no prepared-statement error, and `prune-tokens` ran twice in a
  row taking its advisory lock each time (`skipped_locked=False`), which it could not have done
  through transaction pooling.

- OpenTelemetry 1.45 / instrumentations 0.66b2. Redis arguments are replaced by `?` by the
  instrumentation itself; the incoming query string and the outgoing path are removed by hooks in
  `core/telemetry.py`, each pinned by a mutation-checked test. `tracing()` sets the global provider
  only in the entry points; tests build their own.

## Out of scope

A Redis tier for the cache (SS3), metrics and log export, read replicas (`TASK_QUEUE_SPEC.md` TQ19),
autoscaling, a tracing backend in `docker-compose.yml` (point the endpoint at one), sampling other
than the SDK's default.
