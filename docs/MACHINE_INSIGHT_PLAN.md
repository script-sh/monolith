# Machine insight - the build plan

**Written:** 2026-12-14. **Status: plan, nothing built.** **Decisions and reasons:**
`MACHINE_INSIGHT_WAVE.md` (principles P1-P7, stages M1-M12). This file is the **how**: contracts,
tables, endpoints, agent code, screens, pull requests, tests, order and the demo.

The goal in one sentence: script.sh stops being only a place to **write** scripts for servers and
becomes the place to **see** them - live metrics, everything installed, what changed and who did it,
what is dangerous or unneeded, one health number - and to **act** on that safely through the path it
already has (typed steps, gate, approval, signing, agent, report, drift).

Contents:

1. Where we start (what exists, verified in code)
2. Cross-cutting changes (agent protocol, job signing v2, new tables, permissions, retention)
3. M1 Live metrics
4. M2 Inventory v2 (deep scan)
5. M3 Vulnerabilities across the inventory
6. M4 Package hygiene and new package states
7. M5 Health score
8. M6 Assistant capabilities
9. M7 Change timeline
10. M8 Governed auto-updates
11. M9 Live mode and inspections
12. M10 More facts
13. M11 Fleet views and diagrams
14. M12 Quick actions
15. Frontend: navigation, screens, components, charts
16. Pull requests in order
17. Schedule
18. Testing strategy
19. Demo environment and defence script
20. Risks
21. Open questions

---

## 1. Where we start

Verified in the code on 2026-12-14.

| Piece | Where | State |
|---|---|---|
| Facts collector | `cli/internal/facts/facts.go` | schema 1: hostname, OS, kernel, arch, CPUs, memory, disks (size/free), apt/apk packages with versions (≤10 000), systemd services (active/enabled), uptime |
| Heartbeat | `cli/internal/agent/fleet.go` `Heartbeat` -> `POST /api/v1/agent/heartbeat`, called from `Loop` | every **`--interval`** - the same flag as the playbook poll, **default 5 minutes**; sends `facts` only when its hash changed or `factsEvery` (6 h) passed; server answers **204**; 429 is ignored. Server throttle: `HeartbeatThrottle(limit=1, window_seconds=HEARTBEAT_EVERY_SECONDS)` = one per 20 s **sliding** window per machine (`redis_rate_limiter.py`), failing open |
| Facts model | `monolith/src/app/domain/fleet/facts.py` | strict pydantic, 2 MiB cap, services carry only `active` and `enabled` (no `failed`), stable part as a blob (`facts_hash`), volatile part (`disks`, `uptime`, `collected_at`) in `machines.facts_volatile` |
| Jobs | `domain/machine_jobs/job.py` `JobKind {apply, check}`; agent `cli/internal/agent/jobs.go` refuses other kinds | long-poll `GET /agent/jobs/next`, signed at dispatch (`script.sh-job 1 …`, `domain/signing/comments.py`); `jobs.version_id` and `playbook_id` NOT NULL, `ck_jobs_kind`, an outcome CHECK, `uq_jobs_running` (one running job per machine) and a sequential agent `jobLoop`; the finish body (`FinishRequest`) is `lease, exit_code, error, steps, log` - no structured result |
| Service module | `ServicePayload.state: Literal["started", "stopped"] | None` | no restart or reload |
| Change requests | `change_requests.operator_id` NOT NULL | every request has an operator as proposer |
| Search | no `pg_trgm` in any migration | |
| Notifications | `domain/workspaces/notifications.py` `NotificationEvent` | outbox + worker delivery, webhook and email |
| Vulnerabilities | `VULNERABILITIES_SPEC.md`, `OsvClient`, job `scan-packages` | only packages a playbook installs, from run reports; 500 triples per 15-minute run |
| Worker / jobs | `src/app/worker` (task queue), `src/app/jobs/__main__.py` (cron-style commands) | |
| Partitioned tables | `operator_events`, `ai_usage`, `assistant.messages` with `*_maintain()` SECURITY DEFINER functions, their grants in their own migrations | the pattern to copy |
| Blob sweep | `postgres_blob_sweep.py` `REFERENCES` + the SECURITY DEFINER `prune_blobs()` that lists the referencing tables literally | both must learn every new reference |
| Body limit | `BodySizeLimitMiddleware`, 1 MiB per path unless an exact-path override | |
| Assistant navigation | `domain/assistant/destinations.py` (and the assistant process's own copy) allow machine tabs `overview, packages, services, jobs` | |
| Frontend Fleet | `frontend/src/features/fleet/{api,model,ui}`; machine tabs `overview, packages, services, jobs` (`machine-detail.tsx`) | |
| Charts | `recharts` 3.11.2 in `frontend/package.json` | AreaChart, LineChart, BarChart, RadarChart, Treemap available |
| Routes | `frontend/src/shared/config/routes.ts` `fleet()`, `fleetMachine(id, {tab})` | every path goes through this file |
| Assistant | specialists `fleet`, `insights` with local `chart` / `table` tools | |

---

## 2. Cross-cutting changes

### 2.0 Heartbeat cadence (a fix the whole wave depends on)

Today the heartbeat runs at `--interval`, the playbook poll interval, default **5 minutes**. Metrics
every 5 minutes make useless charts and a "silent for 5 min" alert would fire on every healthy
machine. So:

- the agent gets its own **`--heartbeat`** flag, default **30 s**, independent of `--interval`.
  An **upgraded binary beats every 30 s whatever its unit file says** (the unit carries no
  `--heartbeat`, so the flag default applies); `install.go` writes the flag explicitly from now on;
- 30 s, not 20 s: the server throttle is one per **20 s sliding window** per machine
  (`redis_rate_limiter.py`), so a 20 s heartbeat with ±10 % jitter would hit 429 on every early beat
  and lose that sample; 30 s never does;
- `HEARTBEAT_EVERY_SECONDS` stays 20 (it is the ceiling, not the cadence);
- the body carries `heartbeat_seconds`; **silent** means no heartbeat for **3 × `heartbeat_seconds`**,
  or `ONLINE_WINDOW` (15 min) when it is NULL (an old agent). Today "online" is decided in two
  places, `domain/fleet/machine.py` (the property) and `machine_repository.py` (the SQL filter for the
  Fleet list); both move to this rule in PR 1, with a test that they agree. This one rule is used everywhere: the
  `silent` alert, the health score's `unknown`, the Fleet "offline" badge;
- the body carries **`boot_id`** (`/proc/sys/kernel/random/boot_id`, a new random UUID on every boot)
  and `boot_time` (`/proc/stat` `btime`, for display only) on every beat, stored in
  `machines.boot_id` / `machines.boot_time`. Facts are resent only when their stable hash changes, and
  a reboot does not change it, so `uptime_seconds` inside facts cannot tell the server about a reboot.
  `boot_time` is not used for detection either: it is derived from the clock and moves with NTP
  corrections. "Rebooted" (M7) and "reboot finished" (M12) both mean **`boot_id` changed**.

**Agent cost at 30 s** (today `facts.Collect` runs `dpkg-query` over every package and two `systemctl`
calls on every beat): packages are re-collected only when the mtime of `/var/lib/dpkg/status` (or
`/lib/apk/db/installed`) changed; services and ports every beat. Budget: collection < 50 ms p95 on a
2 000-package fixture host, asserted by a Go benchmark test.

Rows: 2 880 per machine per day raw (48 h = 5 760), negligible for a course-sized fleet.

### 2.1 Agent protocol v2 and facts schema 2

- The agent sends `"protocol": 2`, `heartbeat_seconds`, `boot_id`, `boot_time` and `capabilities: ["metrics",
  "inventory", "live", "inspect", "reboot"]` in the heartbeat body.
- The server answers **`200` with a JSON body only when `protocol >= 2`**, otherwise `204` as today,
  so old agents keep working unchanged. Body (`HeartbeatAnswer`):

```json
{
  "facts_schema": 2,
  "scan": true,
  "live_until": "2026-12-14T15:05:00Z",
  "live_interval_seconds": 2
}
```

- The agent accepts `200` and `204` (`fleet.go` switch), parses the body when present, ignores
  unknown fields.
- The server stores `machines.agent_protocol` (smallint, default 1), `machines.heartbeat_seconds`,
  `machines.agent_capabilities text[]`, so the UI can say "this agent is too old for metrics - update
  it", and dispatch can refuse a kind the agent does not know (2.2).

**Facts schema 2** - additions, all optional:

- each service gains `failed` (`systemctl list-units --type=service --all --output=json`, `active ==
  "failed"`; the availability of `--output=json` on Debian 12 and Ubuntu 24.04 is settled by a
  fixture test, falling back to the plain table);
- `listening[] {proto, address, port, public, process, user}` - **no pid**, which would change the
  stable hash on every service restart; diffed on `(proto, address, port)`;
- `users[] {name, uid, shell, home, groups, sudo}` from `/etc/passwd` and `/etc/group`. **No
  `/etc/shadow` is read** (P2); "locked" is dropped.

These two cheap, security-relevant sections live in the heartbeat facts (not the 6-hour deep scan),
so an opened port or a new sudo user reaches the timeline (M7) within one heartbeat. Facts are sent
only when their hash changes, so steady state costs nothing.

**Order, so no machine goes offline:** the server's `Facts` is `schema_: Literal[1]` with
`extra="forbid"`, and an invalid document fails the heartbeat before `last_seen_at` moves. So:

1. monolith PR 1 widens the model to `Literal[1, 2]` with the optional sections and ships in a
   **release of its own**;
2. the agent sends schema 2 **only when the heartbeat answer says `facts_schema: 2`**; an old server
   answers `204`, so the agent keeps sending schema 1;
3. rollback below PR 1 is not allowed once any agent has sent schema 2 (2.6).

### 2.2 Jobs without a version: `inspect` and `reboot`

**Signing.** Every deployed agent accepts only `script.sh-job 1 … kind=(apply|check)
version=<uuid>` (`cli/internal/minisign/minisign.go`). So:

- `apply` and `check` keep the **v1 comment byte for byte**;
- `inspect` and `reboot` are signed with `script.sh-job 2 job= machine= kind= version= params_sha256=
  not_after= key=`, `version=` empty;
- the agent accepts v1 only for apply/check with a uuid version, v2 only for inspect/reboot with an
  empty one;
- **params are signed as bytes, not recomputed**: the claim carries `params` as a **string** (the
  server's canonical JSON); the agent checks `sha256(string) == params_sha256` and only then
  `json.Unmarshal`s it with `DisallowUnknownFields` into the inspection's own struct. Python's
  canonical form (NFC, `ensure_ascii=False`) and Go's `json.Marshal` (HTML escaping, float format)
  would never agree byte for byte. A cross-language fixture produced by the monolith signer lives in
  `cli/internal/minisign/testdata` like the existing ones;
- dispatching `inspect`/`reboot` to a machine whose `agent_capabilities` lacks the kind is **refused
  `409 agent_too_old`**, never queued.

**Jobs table** (one migration, expand only):

- `version_id` **and** `playbook_id` nullable, under `CHECK ((kind IN ('apply','check')) =
  (version_id IS NOT NULL AND playbook_id IS NOT NULL))`;
- `ck_jobs_kind` replaced: `kind IN ('apply','check','inspect','reboot')`;
- `params text NOT NULL DEFAULT '{}'` - the **exact signed bytes** (2.2 signs them as a string; `jsonb`
  would re-serialise them and break the hash), validated as JSON on insert; `result_hash` (a blob, for inspect results; joins
  `REFERENCES` and `prune_blobs`, 2.3);
- reboot: a new state `awaiting_reboot`. `ck_jobs_state` is replaced to allow it; **`outcome` stays
  NULL** in it (the `outcome_when_finished` CHECK requires an outcome only in `finished`);
  `FinishRequest` gains `rebooting: bool` (only for `reboot`); `uq_jobs_running` becomes `WHERE state IN
  ('running','awaiting_reboot')`, so no other job is claimed for that machine while it reboots; the
  agent itself stops claiming after it acknowledged a reboot, and resumes claiming after 10 minutes if
  it is still running (the reboot never happened; the job is then failed by the sweep). The worker's reaper sweep moves it to
  `finished/ok` when `machines.boot_id` differs from `jobs.claim_boot_id` (the machine's `boot_id` written into the job row when it is claimed), or to `finished/failed` with error "the
  machine did not come back" after 10 minutes);
- the claim (`GET /agent/jobs/next`) skips kinds absent from the machine's `agent_capabilities`, so an
  agent downgraded after dispatch is never handed a job it cannot run;
- queue uniqueness: `uq_jobs_queued` stays for apply/check; new partial indexes
  `uq_jobs_queued_inspect (machine_id, ((params::jsonb)->>'inspection')) WHERE kind='inspect' AND
  state='queued'` and `uq_jobs_queued_reboot (machine_id) WHERE kind='reboot' AND state='queued'`;
- **one job at a time per machine** stays (`uq_jobs_running`, sequential `jobLoop`): an inspection
  queues behind a running apply, and the UI says "waiting for the running job";
- `FinishRequest` gains `result: dict | None` - only for `inspect`, ≤ 256 KiB serialised, validated
  per inspection, stored as a blob; refused for other kinds;
- **OpenAPI break:** `JobResponse.playbook_id/version_id/version_number` and `AgentJob.version_id/
  playbook_id` become nullable; the frontend Jobs tab handles a job without a version ("Inspection:
  top processes", "Reboot") in the **same PR pair**.

### 2.3 New tables (overview)

| Table | Stage | Partitioned | Retention |
|---|---|---|---|
| `machine_metrics` | M1 | by day (no DEFAULT partition) | 48 h |
| `machine_metrics_5m` | M1 | by month | 30 d (setting) |
| `alert_rules`, `alert_states` | M1 | - | live |
| `machine_inventories` (summary row per machine) + blob | M2 | - | latest + previous |
| `machine_inventory_items` (flattened for search) | M2 | - | latest |
| `machine_vulnerabilities` | M3 | - | latest |
| `machine_recommendations`, `recommendation_dismissals` | M4 | - | latest / until evidence changes |
| `machine_health`, `machine_health_daily` | M5 | **no** (≈ 365 rows per machine a year) | 400 d |
| `machine_changes` | M7 | by month | 1 year |
| `watch_rules` | M7 | - | live |
| `update_policies`, `update_runs`, `update_run_machines`, `update_gate_checks` | M8 | - | 1 year |
| inspect results | M9 | blobs referenced by `jobs.result_hash` | 24 h (the job row keeps the hash; a sweep clears it) |
| `machine_actions` (quick action log) | M12 | - | 1 year |

- Partitioned tables get a `*_maintain()` SECURITY DEFINER function (create ahead, drop past). As the
  existing ones do, **its `GRANT EXECUTE` lives in its migration**, not in `app-grants.sql`; the
  runtime role gets no DDL. `env.py` `include_object` hides the partitions.
- **Blob references:** every new referencing column (`machine_inventories.inventory_hash`,
  `machine_inventories.previous_hash`, `machines.facts_previous_hash`, `jobs.result_hash`) needs
  three things in one migration: the column in `REFERENCES` (`postgres_blob_sweep.py`), the foreign
  key, and **`CREATE OR REPLACE FUNCTION prune_blobs()`** with the new `NOT EXISTS (…)` clause -
  `prune_blobs()` lists its tables literally, so a RESTRICT foreign key it does not know would abort
  the nightly prune. The existing REFERENCES-vs-catalog test is extended to compare against the
  function's body (`pg_get_functiondef`).
- Every table with a `workspace_id` is read only through the workspace scope (`assert_can`).

### 2.4 Permissions

| Action | Role |
|---|---|
| See metrics, inventory, vulnerabilities, recommendations, health, timeline, fleet views | viewer |
| Go live on a machine | viewer (throttled, 2.5) |
| Dismiss a recommendation, run an inspection (top, disk usage, boot), request a rescan | editor |
| Service log inspection and its result | editor runs it; the result is readable only by **its requester and admins** (A7) |
| Make a playbook from recommendations | editor (publishing follows existing rules) |
| Quick actions, reboot | **admin only**; an editor gets `403 admin_required` with "ask an admin" (no change request without an operator) |
| Alert rules, watch rules, update policies, scan settings | admin |

Operators reach the reads through capabilities (M6) and never the actions directly.

### 2.5 Throttles

| Endpoint | Limit | Fails |
|---|---|---|
| heartbeat | 1 per 20 s sliding window per machine (unchanged); the agent beats every 30 s | open |
| `POST /agent/live` | 1 / 1.5 s per machine, only while `live_until` is in the future | open |
| `POST /agent/inventory` | 1 / 5 min per machine; on 429 the agent keeps a **pending-scan flag** and retries after `Retry-After`, so the scan after an apply is never lost | closed |
| `POST /machines/{id}/scan` | 1 / min per machine | closed |
| `POST /machines/{id}/live` | 10 / min per person; at most 20 machines live per workspace | closed |
| inspections | 6 / min per person; one queued per inspection kind per machine (2.2) | closed |
| fleet search | 30 / min per person | open |

### 2.6 Compatibility and rollback

`DEPLOY_SPEC.md`: every schema change must be safe under the previous release's code, and a rollback
goes image first. The previous image **reads** rows this wave writes, so each PR that adds a value
names its reverse order.

| PR adds | The previous image would | Rollback order |
|---|---|---|
| facts schema 2 (PR 1 server, PR 2 agent) | fail to validate a schema-2 blob on machine detail (`forbid`) | **not rolled back below PR 1** once agents sent schema 2; if it must be: set the server's advertised `facts_schema` to 1 (agents fall back on their next beat), wait 6 h + one beat so every machine's latest blob is schema 1, then roll back |
| metrics, alerts, inventory, vulnerabilities, recommendations, health, changes tables | ignore them (new tables only) | image first; tables stay; downgrade drops them |
| `jobs` kinds `inspect`/`reboot`, NULL `version_id`/`playbook_id` | crash mapping those rows (Jobs tab, claim) | stop `api`/`worker`/`mcp`; `DELETE FROM jobs WHERE kind IN ('inspect','reboot')`; downgrade with the newer migrator (restores CHECKs and NOT NULL); start the previous image |
| package states `latest`/`purged`, `version`; service `restarted`/`reloaded` (compiler bump) | fail to validate those steps for `/targets/*`, explain, fork, restore | versions using them are left in place and listed as "unservable after rollback" (`/pull` still serves their stored bytes - the compiled script is a blob); the downgrade refuses while such steps exist unless run with `alembic downgrade -x force_new_states=1`, which revokes those versions |
| `OperatorKind('updates')` | fail listing operators | delete the `updates` operators and their change requests (withdrawn), then downgrade |
| new `NotificationEvent` values | fail reading channel subscriptions / the outbox | remove the values from subscriptions, deliver or drop pending outbox rows with them, then downgrade |
| system playbooks (`playbooks.system_kind`) | list them as ordinary playbooks | acceptable for a rollback (visible, harmless); downgrade drops the column after revoking their versions |

**Feature flags** (settings, default on in development, read per request): `MACHINE_INSIGHT_LIVE`,
`MACHINE_INSIGHT_INSPECT`, `MACHINE_INSIGHT_ACTIONS`, `MACHINE_INSIGHT_UPDATES`,
`MACHINE_INSIGHT_ALERTS`. Off -> the endpoints answer `404 feature_off`, the worker skips the stage's
tasks, the heartbeat answer never sets `live_until`, the UI hides the stage. A stage can be switched
off without a deploy of code.

### 2.7 Lock order and scheduling

- New rows join the documented order **organisation → playbook → workspace → operator → change
  requests → update run → jobs**; system playbooks are playbooks and take the playbook position;
  `machine_actions` is written last, with the jobs.
- Periodic work (rollup every 5 min, alert evaluation every minute, update planning and gates every
  minute) is **not** a host-cron `jobs` container per minute: the worker gets a **new periodic loop** (today it has only the reaper loop) that enqueues a
  task with `dedupe_key = <kind>:<minute bucket>` and `run_at`; state lives in rows, so nothing is
  kept in process memory. Daily work (partition maintenance, health snapshot) stays in
  `deploy/crontab.example` as `jobs` commands, each listed there.

## 3. M1 Live metrics

### 3.1 Agent: `cli/internal/metrics/`

Files: `metrics.go` (sampler), `proc.go` (parsers, pure, tested on fixtures), `metrics_test.go`.

```go
type Sample struct {
    At            time.Time
    CPUBusy       uint64            // jiffies, from /proc/stat "cpu"
    CPUTotal      uint64
    PerCPU        []CPUCounters     // for the per-core heatmap (M9)
    Load1, Load5, Load15 float64
    MemTotalKB, MemAvailableKB, MemCachedKB, MemBuffersKB, SwapTotalKB, SwapFreeKB int64
    DiskRead, DiskWritten uint64    // sectors * 512, whole disks only
    NetRx, NetTx  uint64            // bytes, physical interfaces only
    Processes     int
    Threads       int               // from /proc/loadavg 4th field
}

type Aggregate struct {
    IntervalSeconds   int       `json:"interval_seconds"`
    Samples           int       `json:"samples"`
    CPUPercentAvg     *float64  `json:"cpu_percent_avg"`
    CPUPercentMax     *float64  `json:"cpu_percent_max"`
    CPUPerCore        []float64 `json:"cpu_per_core,omitempty"`   // avg per core, ≤256
    Load1, Load5, Load15 float64 `json:"load1" …`
    MemoryUsedMB      int64     `json:"memory_used_mb"`
    MemoryUsedMaxMB   int64     `json:"memory_used_max_mb"`
    MemoryCachedMB    int64     `json:"memory_cached_mb"`
    MemoryTotalMB     int64     `json:"memory_total_mb"`
    SwapUsedMB        int64     `json:"swap_used_mb"`
    DiskReadBps       *float64  `json:"disk_read_bps"`
    DiskWriteBps      *float64  `json:"disk_write_bps"`
    NetRxBps          *float64  `json:"net_rx_bps"`
    NetTxBps          *float64  `json:"net_tx_bps"`
    Processes         int       `json:"processes"`
    Disks             []DiskUse `json:"disks"`                     // mount, used_percent, inodes_used_percent
}
```

- A goroutine samples every 5 s (6 samples per 30 s heartbeat) into a ring of the last 64 samples (`sync.Mutex`). `Heartbeat`
  calls `metrics.Aggregate(since lastSent)`; rates come from the first and last sample in the
  window; a counter that went **down** (wrap or reboot) restarts the window from that sample.
- Disk devices: `/sys/block/*` minus `loop*`, `ram*`, `zram*`, `dm-*` only when not the root device's
  parent; partitions excluded (`/sys/block/<dev>/<part>` is a partition, not in `/sys/block`).
- Interfaces: `/sys/class/net/*` with a `device` link (physical) or named `eth*`, `en*`, `wl*`;
  never `lo`, `docker*`, `veth*`, `br-*`, `virbr*`, `cni*`, `flannel*`.
- Inodes: `statfs.Files/Ffree` per mount from the existing `disks()` loop.
- First heartbeat after start: one sample only -> every rate `null`.
- `Heartbeat` body gains `"metrics": aggregate` on **every** heartbeat (not only when facts change).
- Cost budget: one sample < 2 ms, no exec; a test reads fixtures, not the host.

### 3.2 Backend

**Domain** `domain/fleet/metrics.py`:

```python
class DiskUse(_Strict):
    mount: _Short
    used_percent: Annotated[float, Field(ge=0, le=100)]
    inodes_used_percent: Annotated[float | None, Field(ge=0, le=100)] = None

class MetricsSample(_Strict):
    interval_seconds: Annotated[int, Field(ge=1, le=600)]
    samples: Annotated[int, Field(ge=1, le=1000)]
    cpu_percent_avg: Annotated[float | None, Field(ge=0, le=100)] = None
    cpu_percent_max: Annotated[float | None, Field(ge=0, le=100)] = None
    cpu_per_core: Annotated[list[Annotated[float, Field(ge=0, le=100)]], Field(max_length=256)] = []
    load1: Annotated[float, Field(ge=0, le=100_000)] = 0
    load5: …; load15: …
    memory_used_mb / memory_used_max_mb / memory_cached_mb / memory_total_mb / swap_used_mb: int ge=0
    disk_read_bps / disk_write_bps / net_rx_bps / net_tx_bps: float | None, ge=0, le=1e12
    processes: Annotated[int, Field(ge=0, le=10_000_000)] = 0
    disks: Annotated[list[DiskUse], Field(max_length=20)] = []
```

A sample that fails validation is **dropped** (logged with the machine id, counted in a metric), and
the heartbeat still succeeds - a broken metric must not make a machine look offline.

**Tables** (migration `machine_metrics`):

```sql
CREATE TABLE machine_metrics (
  machine_id uuid NOT NULL REFERENCES machines(id) ON DELETE CASCADE,
  workspace_id uuid NOT NULL,
  at timestamptz NOT NULL,
  interval_seconds smallint NOT NULL,
  cpu_avg real, cpu_max real,
  load1 real, load5 real, load15 real,
  mem_used_mb integer, mem_used_max_mb integer, mem_cached_mb integer, mem_total_mb integer,
  swap_used_mb integer,
  disk_read_bps double precision, disk_write_bps double precision,
  net_rx_bps double precision, net_tx_bps double precision,
  processes integer,
  disks jsonb NOT NULL DEFAULT '[]',
  cpu_per_core real[]
) PARTITION BY RANGE (at);
CREATE INDEX ON machine_metrics (machine_id, at DESC);

CREATE TABLE machine_metrics_5m (
  machine_id uuid NOT NULL, workspace_id uuid NOT NULL,
  bucket timestamptz NOT NULL,            -- start of the 5-minute bucket
  samples smallint NOT NULL,
  cpu_avg real, cpu_max real, cpu_p95 real,
  load1_avg real, mem_used_avg_mb integer, mem_used_max_mb integer, mem_total_mb integer,
  swap_used_max_mb integer,
  disk_read_bps_avg double precision, disk_write_bps_avg double precision,
  net_rx_bps_avg double precision, net_tx_bps_avg double precision,
  disks_max jsonb NOT NULL DEFAULT '[]',   -- max used_percent per mount
  PRIMARY KEY (machine_id, bucket)
) PARTITION BY RANGE (bucket);
```

- `machine_metrics_maintain()` creates partitions 3 days ahead, drops raw older than 2 days and
  rollups older than `METRICS_ROLLUP_DAYS` (default 30).
- `machines` gains summary columns for the list: `metrics_at`, `cpu_now real`, `mem_used_now_mb`,
  `disk_max_used_percent real`, written in the heartbeat transaction.

**Use cases** `application/fleet/metrics.py`:

- `Heartbeat.execute` (existing) stores the sample (one INSERT) and the summary columns. `at` is the
  **server clock**, never the agent's; the INSERT runs in a **SAVEPOINT** - on any error (a missing
  partition, a constraint) the sample is dropped and counted, and the heartbeat itself still commits,
  so a broken metric never makes a machine look offline. There is **no DEFAULT partition**: PostgreSQL
  refuses to create a day partition while the DEFAULT one holds rows for that day, so after a
  maintenance gap it would block maintenance for good. A missing day partition only loses samples
  (counted, and an alert in the worker's own health metric), and `machine_metrics_maintain()` creates
  7 days ahead.
- `RollupMetrics` (worker task `metrics.rollup`, enqueued every 5 min by the worker's periodic loop,
  2.7): for every closed bucket in the last 30 min, `INSERT … SELECT … GROUP BY machine_id,
  date_bin('5 minutes', at, 'epoch') ON CONFLICT (machine_id, bucket) DO UPDATE` - idempotent.
  p95 via `percentile_cont(0.95)`.
- `MachineMetrics.series(actor, machine_id, range, fields)`:
  - `1h`: raw, every point (≤180);
  - `6h`: raw binned to 1 min (≤360);
  - `24h`: raw binned to 2 min (≤720);
  - `7d`: rollup binned to 15 min (≤672);
  - `30d`: rollup binned to 1 h (≤720).
  Gaps (no heartbeat) are returned as explicit `null` points so charts draw breaks, not lines across
  an outage.

**Endpoints** (`routers/metrics.py`, new):

| Method | Path | Role | Answer |
|---|---|---|---|
| GET | `/machines/{id}/metrics?range=&fields=cpu,memory,disk_io,net,load,disks` | viewer | `{range, step_seconds, points: [{at, cpu_avg, cpu_max, …}], disks: [{mount, points}]}` |
| GET | `/machines/{id}/metrics/summary?range=24h` | viewer | avg / p95 / max per metric, for tiles and the health score |
| GET | `/fleet/metrics/sparklines?machine_ids=…&metric=cpu` | viewer | 48 points per machine (30-min buckets over 24 h), ≤100 machines per call |

The Fleet list response gains `metrics_now {cpu, memory_percent, disk_max_percent, at}`.

### 3.3 Alerts

```sql
CREATE TABLE alert_rules (
  id uuid PRIMARY KEY, workspace_id uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  name varchar(100) NOT NULL,
  metric varchar(32) NOT NULL,        -- cpu | memory_percent | swap_mb | disk_percent | inodes_percent | load_per_cpu | silent
  operator varchar(2) NOT NULL,       -- > | <
  threshold real NOT NULL,
  for_minutes smallint NOT NULL CHECK (for_minutes BETWEEN 0 AND 1440),  -- 0 only for `silent`
  CHECK (metric = 'silent' OR for_minutes >= 1),
  mount varchar(200),                 -- disk rules; null = any mount
  selector jsonb NOT NULL DEFAULT '{}',
  severity varchar(10) NOT NULL DEFAULT 'warning',  -- info | warning | critical
  muted_until timestamptz,
  created_by bigint, created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE alert_states (
  rule_id uuid REFERENCES alert_rules(id) ON DELETE CASCADE,
  machine_id uuid REFERENCES machines(id) ON DELETE CASCADE,
  pending_since timestamptz, firing_since timestamptz, resolved_at timestamptz,
  last_value real,
  PRIMARY KEY (rule_id, machine_id)
);
```

- Worker task `alerts.evaluate` every minute (worker periodic loop, 2.7): for each rule, the
  matching machines (selector, not revoked), the condition over raw samples of the last `for_minutes`;
  state machine `ok -> pending -> firing -> ok` with one notification on `firing` and one on
  resolve; `silent` uses `machines.last_seen_at` against 3 x `heartbeat_seconds` (2.0), never a fixed
  number, so an old 5-minute agent does not alert forever.
- New `NotificationEvent`: `ALERT_FIRING = "alert.firing"`, `ALERT_RESOLVED = "alert.resolved"`.
- Defaults inserted with a new workspace (and by the migration for existing ones): `disk_percent > 90
  for 5`, `silent` (fires once the silent threshold of 2.0 is passed, `for_minutes` = 0),
  `memory_percent > 95 for 10`.
- Endpoints: `GET/POST /workspaces/{id}/alert-rules`, `PATCH/DELETE /alert-rules/{id}`, `POST
  /alert-rules/{id}/mute {minutes}`, `GET /workspaces/{id}/alerts?state=firing` (open alerts for the
  bell and the dashboard). Every change lands in `workspace_events`.

### 3.4 Frontend

- `features/metrics/{api,model,ui}`:
  - `use-machine-metrics.ts` (TanStack Query, `refetchInterval` 20 s, 2 s in live mode via SSE, M9);
  - `metric-chart.tsx` - one recharts `AreaChart` with a shared time axis, tooltips with units,
    gaps drawn as breaks (`connectNulls={false}`), colours from tokens;
  - `stat-tile.tsx` - current value, 24h avg, delta arrow;
  - `range-switch.tsx` - 1h / 6h / 24h / 7d / 30d in the URL (`?range=`, through `routes.ts`).
- Machine page **Overview** tab (rebuilt): header (name, OS, uptime, health ring from M5, live
  badge), a row of tiles (CPU, memory, swap, load, disk max, network), four charts (CPU avg + max
  band, memory used/cached stacked, disk read/write, network rx/tx mirrored), disks as horizontal bars
  (used %, inodes %).
- Fleet list: columns CPU now, memory now, disk max, CPU sparkline (recharts `LineChart` without axes,
  48 points), alert dot.
- Settings -> **Alerts**: table of rules, editor dialog (metric, threshold, minutes, selector, severity),
  mute.
- Top bar: an alerts bell with the count of firing alerts (workspace), dropdown list.

### 3.5 Tests

- cli `proc_test.go`: `/proc/stat` counter wrap; a disk appears mid-window; `/proc/net/dev` with a
  `veth` is excluded; first aggregate has null rates.
- monolith unit: `MetricsSample` refuses 101 %; a heartbeat with an invalid sample still updates
  `last_seen_at`.
- integration: rollup run twice on the same window equals one run; the 24h series never exceeds 720
  points and carries `null` for a 10-minute gap; an alert at exactly `for_minutes` fires once and
  resolves once; a muted rule never notifies.
- frontend: range switch keeps the tab in the URL; chart draws a gap for nulls.

---

## 4. M2 Inventory v2 (deep scan)

### 4.1 Agent: `cli/internal/inventory/`

One file per section, each a pure parser over a `Source` (files + read-only commands, `LC_ALL=C`)
plus a fixture test. Runs in its own goroutine, never inside the heartbeat; total budget 30 s
(`context.WithTimeout`), each section 10 s; a section that times out is `{"error": "timeout"}`.

| File | Section | Command / files |
|---|---|---|
| `apt.go` | `upgradable`, `autoremovable`, `residual_configs`, `manual`, `sources`, `apt_cache_age_seconds`, per package `source`, `priority`, `essential`, `installed_size_kb`, `section` | `apt list --upgradable`, `apt-get -s -o Debug::NoLocking=1 autoremove`, `dpkg-query -W -f='${Package}\t${Version}\t${source:Package}\t${source:Version}\t${Priority}\t${Essential}\t${Installed-Size}\t${Section}\t${db:Status-Status}\n'`, `apt-mark showmanual`, mtime of `/var/lib/apt/lists` |
| `apk.go` | the same for Alpine | `apk list -I`, `apk version -l '<'`, `/etc/apk/world`, `/lib/apk/db/installed` (origin `o:`, size `I:`) |
| `kernels.go` | `kernels {running, installed[]}` | `uname -r`, `linux-image-*` from dpkg |
| `python.go` | `python[] {name, version, location, root, installer}` | `*.dist-info/METADATA` + `INSTALLER` under system site dirs and venvs (`pyvenv.cfg`) under scan roots |
| `node.go` | `node[] {name, version, location, root}` | `package.json` of global modules and top-level `node_modules/*` of projects under scan roots |
| `docker.go` | `containers[]`, `images[]` | HTTP `GET` only over `/var/run/docker.sock`: `/containers/json?all=1`, `/images/json`; fields whitelisted: no `Env`, label **keys only** plus the values of `com.docker.compose.project` and `com.docker.compose.service`, no `Mounts` sources. The socket is root-equivalent; the client has no method but `GET` |
| `ports.go` (lives in `cli/internal/facts`, sent with heartbeat facts, see 2.1) | `listening[] {proto, address, port, public, process, user}` - no pid; deduplicated on `(proto, address, port)` (`SO_REUSEPORT` gives several sockets per port); UDP only for sockets bound to a fixed port below 32768, so ephemeral client sockets make no noise | `/proc/net/{tcp,tcp6,udp,udp6}` state `0A` (LISTEN) / UDP bound, inode -> `/proc/<pid>/fd/*` -> `comm`, owner uid -> name |
| `users.go` (in heartbeat facts, see 2.1) | `users[] {name, uid, shell, home, groups, sudo}` | `/etc/passwd` (uid ≥1000 or uid 0, or a real shell), `/etc/group`, `/etc/sudoers.d` file names only. `/etc/shadow` is never opened (P2) |
| `reboot.go` | `reboot_required {required, packages[]}` | `/var/run/reboot-required(.pkgs)` |
| `lastused.go` | `last_used {package: {atime, files}}` | M4 |
| `schedules.go`, `security.go`, `tls.go`, `hardware.go`, `network.go`, `journal.go`, `configs.go` | M10 | |

Scan roots (`agent.yaml` `scan_roots`, default `/opt`, `/srv`, `/var/www`, `/home/*`, `/root`):
walk with `filepath.WalkDir`, depth ≤ 4 for venvs and projects, skip `.git`, nested `node_modules`,
`proc`, `sys`, `dev`, any mount whose type is `nfs*`, `cifs`, `smb*`, `fuse.*`, `9p`; never follow
symlinks out of the root; stop at 50 roots, 5 000 items per root and **20 000 items in total**,
setting `truncated`.

Reading files users control, as root (a local user can plant anything under `/home`): every file is
opened with `O_RDONLY|O_NOFOLLOW|O_NONBLOCK`, `fstat` must say regular file (a FIFO named `METADATA`
would otherwise block the read forever - a context cannot cancel a blocking read), at most 64 KiB is
read, and a path whose `filepath.EvalSymlinks` leaves the root is skipped. Scan commands run under
`nice -n 10` and `ionice -c3`. Fixture tests: a FIFO, a symlinked parent directory, a 1 GB file.

Document:

```json
{
  "schema": 1,
  "scanned_at": "…", "duration_ms": 4120,
  "sections": {
    "apt": {"upgradable": [{"name":"openssl","current":"3.0.13-0ubuntu3.1","candidate":"3.0.13-0ubuntu3.5","security":true}],
            "autoremovable": ["libfoo1"], "residual_configs": ["oldpkg"], "manual": ["nginx","telnet"],
            "packages": {"openssl": {"source":"openssl","source_version":"3.0.13-0ubuntu3.1","priority":"important","essential":false,"size_kb":2072,"section":"utils"}},
            "cache_age_seconds": 86400},
    "kernels": {"running":"6.8.0-45-generic","installed":["6.8.0-31-generic","6.8.0-45-generic"]},
    "python": {"items":[{"name":"requests","version":"2.25.0","location":"/opt/app/.venv","installer":"pip"}],"truncated":false},
    "node": {"items":[], "truncated": false},
    "containers": {"items":[{"name":"redis","image":"redis:6.2","image_id":"sha256:…","state":"running","ports":["0.0.0.0:6379->6379/tcp"],"created":"…"}]},
    "images": {"items":[…]},
    "reboot_required": {"required": true, "packages": ["linux-image-6.8.0-45-generic"]}
  },
  "errors": {"node": "timeout"}
}
```

When: at agent start (after 60 s), every 6 h (jittered ±10 %), when a heartbeat answer has `scan:
true`, and after every finished `apply` job (so a fix is seen within a minute). Sent to `POST
/api/v1/agent/inventory` gzip-compressed (`Content-Encoding: gzip`), **compressed ≤ 2 MiB, raw ≤ 8
MiB** - the one size rule, used by the agent, the server and the tests. The server needs an exact-path
override in `BodySizeLimitMiddleware` (`/api/v1/agent/inventory`: 2 MiB; the default is 1 MiB) and a
gzip reader that stops at 8 MiB of output without reading further.

### 4.2 Backend

- `domain/fleet/inventory.py`: strict models per section with the bounds above; names and versions
  checked with the same character classes as `VULNERABILITIES_SPEC.md` V2 for packages, PyPI/npm name
  rules for libraries; anything else cut to 200 characters and control characters removed.
- Storage: the document is a **blob** (stable part: everything but `scanned_at`, `duration_ms`);
  `machine_inventories` (machine_id PK, inventory_hash FK blobs, scanned_at, duration_ms, counts:
  packages, upgradable, security_upgradable, autoremovable, python, node, containers, public_ports,
  sudo_users, reboot_required, errors jsonb). `inventory_hash` joins `REFERENCES` in
  `postgres_blob_sweep.py`.
- Flattened search table, rewritten per machine in the same transaction:

```sql
CREATE TABLE machine_inventory_items (
  machine_id uuid NOT NULL REFERENCES machines(id) ON DELETE CASCADE,
  workspace_id uuid NOT NULL,
  kind varchar(16) NOT NULL,     -- package | python | node | container | image | port | user | service | cron | cert
  name varchar(200) NOT NULL,
  version varchar(200),
  detail jsonb NOT NULL DEFAULT '{}',   -- location, source package, public, process …
  location varchar(300) NOT NULL DEFAULT '',   -- venv/project path, proto/address for a port, container name
  PRIMARY KEY (machine_id, kind, name, version, location)    -- version '' when none
);
CREATE INDEX ON machine_inventory_items (workspace_id, kind, name);
CREATE INDEX ON machine_inventory_items USING gin (name gin_trgm_ops);  -- substring search
-- needs CREATE EXTENSION pg_trgm in the migration: a trusted extension since PG 13, so the
-- non-superuser migration owner may create it - to verify on the stack; fallback: prefix search
-- on the btree index (name LIKE 'q%') and no substring search
```

- Use cases: `StoreInventory` (agent credential, throttle, decompress with the cap, validate **in
  `asyncio.to_thread`**, put blob, move the old hash to `previous_hash`, upsert the summary, enqueue
  `fleet.inventory_stored`) - the request does not flatten 20 000 rows; the task `fleet.inventory_stored`
  replaces that machine's search rows, then enqueues M3 (a scan of this machine's triples), M4, M5 and
  M7 (`fleet.diff` with both hashes);
  `MachineInventory.get(actor, id, section)`; `FleetSearch.search(actor, workspace, q, kind,
  version_op, version)`; `RequestScan` (sets `machines.inventory_requested_at`; the next heartbeat
  answer carries `scan: true` once).
- Endpoints:

| Method | Path | Role |
|---|---|---|
| POST | `/agent/inventory` | machine credential |
| GET | `/machines/{id}/inventory?section=` | viewer |
| POST | `/machines/{id}/scan` | editor |
| GET | `/workspaces/{id}/fleet/search?q=&kind=&op=&version=&page=` | viewer; answer: groups by `(kind, name)` with versions and machines `[{machine_id, name, version, detail}]` |

### 4.3 Frontend

Machine page tabs become: **Overview · Metrics · Inventory · Security · Vulnerabilities ·
Recommendations · Timeline · Tools · Jobs** (`MACHINE_TABS` extended; Packages and Services move under
Inventory). `?tab=packages` and `?tab=services` stay as **aliases** that open Inventory on that
sub-tab, so the assistant's `navigate` allow-list (`domain/assistant/destinations.py`, and the
assistant process's own copy) and the onboarding `data-spotlight` targets keep working; the new tabs
are added to both destination lists in the same PR. Inventory has sub-tabs Packages (with source, size, manual/auto, upgradable badge),
Python, Node, Containers, Images, Ports (public ones red), Users (sudo badge), Services, Schedules
(M10). Each: client-side search, sort, count, "scanned 3 h ago · Rescan", a section error says what
failed.

Fleet: a search page `/fleet/search` with a kind filter and version comparison, results grouped,
each version a chip with its machine count (a small bar chart: machines per version).

### 4.4 Tests

- cli: malicious `METADATA` (`Name: x\nVersion: y` injection, 10 KB value) is cut; symlink loop
  terminates; container env never appears in the document (fixture with `Env`); `apt list` header
  line ignored; `/proc/net/tcp6` address `00000000000000000000000000000000` is public.
- monolith: two venvs with the same `requests` version store two rows; 1.5 MiB gzip is accepted; a new
  inventory replaces only that machine's items; over 2 MiB compressed or 8 MiB raw is refused while the machine stays
  seen; a gzip bomb (small compressed, huge raw) is refused at 8 MiB without reading further.

---

## 5. M3 Vulnerabilities across the inventory

- `scan-packages` (existing job) reads triples from three sources: run reports (as today),
  `machine_inventory_items` packages (ecosystem from the machine's OS, name = **source** package,
  version = source version), python items (`PyPI`, normalised name per PEP 503: lower case, runs of
  `-_.` to `-`), node items (`npm`). One OSV `querybatch` per 1 000 triples (OSV's limit), cache per triple a day. Today the job takes
  500 triples per 15-minute run, so a first inventory of 3 machines (about 4 000 triples) would take
  2 hours: `StoreInventory` enqueues a scan **task for that machine's triples** right away, and
  `BATCH` becomes a setting (`OSV_SCAN_BATCH`, 5 000 for the demo, which is pre-warmed before the
  defence).
- `machine_vulnerabilities` (machine_id, kind, package, version, advisory_id, cve, severity, cvss,
  fixed_version, summary, first_seen_at), rewritten per machine when its triples are checked.
- Severity: CVSS v3/v4 base score from OSV `severity` -> critical ≥9, high ≥7, medium ≥4, low;
  else the distribution's `database_specific.severity`/priority; else `unknown`.
- `GET /machines/{id}/vulnerabilities` - fixable first, grouped by package, with "upgrade to X";
  `GET /workspaces/{id}/vulnerabilities/summary` - per machine counts by severity, and the top 20
  advisories across the fleet with how many machines each affects.
- New notification `vulnerability.critical_found` (first time a fixable critical appears on a machine).
- Frontend: Vulnerabilities tab (table, severity chips, filter fixable only, link to the advisory),
  severity donut chart; Fleet column "critical/high"; dashboard widget "top advisories".
- Tests: PEP 503 normalisation (`Django_REST.framework` -> `django-rest-framework`); apt cache older
  than 7 days marks findings "may be stale"; a package present in both a report and the inventory is
  one finding, not two.

---

## 6. M4 Package hygiene and new package states

### 6.1 Rules engine `domain/fleet/hygiene.py`

```python
class Rule(StrEnum):
    SECURITY_UPDATE = "security_update"; FIXABLE_VULNERABILITY = "fixable_vulnerability"
    UPDATE = "update"; AUTOREMOVE = "autoremove"; RESIDUAL_CONFIG = "residual_config"
    OLD_KERNEL = "old_kernel"; REBOOT_PENDING = "reboot_pending"; IDLE_SERVICE = "idle_service"
    UNUSED_PROGRAM = "unused_program"; OUTDATED_LIBRARY = "outdated_library"
    DUPLICATE_RUNTIME = "duplicate_runtime"; LARGE_UNUSED = "large_unused"
    PUBLIC_DATABASE_PORT = "public_database_port"; OLD_DOCKER_IMAGES = "old_docker_images"

@dataclass(frozen=True)
class Recommendation:
    rule: Rule
    subject: str                    # package / unit / port
    group: Literal["security", "updates", "cleanup", "maybe_unused", "exposure"]
    confidence: Literal["certain", "likely", "possible"]
    evidence: Mapping[str, object]  # the facts that produced it, shown verbatim
    step: Mapping[str, object] | None   # typed step payload, or None for advice only
    saves_mb: int | None            # for cleanup, from installed size
    evidence_key: str               # sha256 of evidence; a dismissal holds while it is equal

def recommend(inputs: HygieneInputs) -> list[Recommendation]: ...
```

`HygieneInputs`: facts, inventory, vulnerabilities, 14-day service history (from M7 events or a
`service_seen` summary), packages managed by playbooks applied to the machine in 30 days
(`MachinePlaybooks` + version steps), running executables, the guard list.

Rule details (all in one table in code, one test each):

| Rule | Condition | Step |
|---|---|---|
| security_update | in `upgradable` with `security` | `package {name, state: latest}` |
| fixable_vulnerability (off until M3 ships) | M3 fixable, apt/apk package | `package latest`; python/node: advice "pip install -U name>=fixed in <location>" |
| update | in `upgradable`, not security | `package latest` |
| autoremove | in `autoremovable` and not guarded | `package absent` |
| residual_config | dpkg `config-files` | `package purged` |
| old_kernel | installed kernels minus running minus newest | `package absent` |
| reboot_pending | reboot flag | none (M12 action "reboot") |
| idle_service | unit present, `enabled=false` and `active=false` for 14 days - known from the facts history (facts are sent only when they change, so "14 days" = no `service_started`/`enabled` event in M7's timeline since a document that already showed it idle; before M7 exists the rule is off), its package manual, no installed reverse dependency | `package absent` |
| unused_program | manual, no reverse dependency, no running exe from it, newest atime of its executables > 90 days, mount `relatime`/`strictatime` | `package absent` |
| large_unused | `unused_program` or `idle_service` with installed size > 100 MB | same, sorted by `saves_mb` |
| duplicate_runtime | > 1 `python3.X` or > 1 major `nodejs` | advice |
| outdated_library | off until open question 3 is settled | advice |
| public_database_port | listening public on 5432, 3306, 6379, 27017, 9200, 11211, 5672, 2379 | advice + M12 "close port" |
| old_docker_images | images not used by any container, older than 30 days | advice + M12 "free disk" |

Guard list (never `absent`/`purged`): priority `required`/`important`, `Essential: yes`, the
running kernel and its `linux-modules-*`, the agent package, `openssh-server`, `openssh-client`,
`sudo`, `systemd*`, `udev`, `apt`, `dpkg`, `apk-tools`, `ca-certificates`, `tzdata`, `netplan*`,
`cloud-init`, `ifupdown`, `network-manager`, `grub*`, `shim*`, `linux-firmware`, any package a
playbook applied in 30 days manages, any package owning a running executable.

Reverse dependencies: from `dpkg-query -W -f='${Package}\t${Depends}\t${Pre-Depends}\t${Recommends}'`
collected in the deep scan (`apt.reverse_deps` as a compact `{package: [dependents]}` for manual
packages only, ≤5 000 edges).

### 6.2 `last_used` in the agent

For candidates (manual, no reverse dependency, ≤ 300): `dpkg -L pkg` (apk: `/lib/apk/db/installed`
`R:` lines with `F:` dirs) filtered to `/usr/bin`, `/usr/sbin`, `/bin`, `/sbin`, `/usr/lib/<pkg>`;
`stat` each, newest atime; mount options from `/proc/mounts`: `noatime` -> `null`. Running executables:
`readlink /proc/*/exe` set (deleted ones with ` (deleted)` suffix stripped).

### 6.3 Storage and endpoints

```sql
CREATE TABLE machine_recommendations (
  machine_id uuid REFERENCES machines(id) ON DELETE CASCADE, workspace_id uuid NOT NULL,
  rule varchar(32) NOT NULL, subject varchar(200) NOT NULL, grp varchar(16) NOT NULL,
  confidence varchar(8) NOT NULL, evidence jsonb NOT NULL, step jsonb, saves_mb integer,
  evidence_key char(64) NOT NULL, computed_at timestamptz NOT NULL,
  PRIMARY KEY (machine_id, rule, subject)
);
CREATE TABLE recommendation_dismissals (
  machine_id uuid REFERENCES machines(id) ON DELETE CASCADE, rule varchar(32), subject varchar(200),
  evidence_key char(64) NOT NULL, dismissed_by bigint, reason varchar(500), dismissed_at timestamptz,
  PRIMARY KEY (machine_id, rule, subject)
);
```

| Method | Path | Role |
|---|---|---|
| GET | `/machines/{id}/recommendations?group=` | viewer (dismissed hidden, `?include_dismissed=1`) |
| POST | `/machines/{id}/recommendations/dismiss {rule, subject, reason}` | editor |
| POST | `/machines/{id}/recommendations/draft {items: [{rule, subject}]}` | editor -> a **draft** (steps, targets from the machine's OS family, gate findings), same shape as `POST /playbooks/generate`'s draft, so the existing draft editor opens it |
| GET | `/workspaces/{id}/recommendations/summary` | viewer: counts per rule across machines, `saves_mb` total |
| POST | `/workspaces/{id}/recommendations/draft {rule, subjects, selector}` | editor: one draft for the same finding on many machines |

Recomputed by the task `fleet.recommend` after an inventory is stored, after vulnerabilities change
and daily (idle/unused windows move with time).

### 6.4 New package states (compiler)

- A drift check skips the index refresh, so `latest` is checked against the machine's **last** index
  (stated in the module docs); on apk the apply branch runs `apk update` after `DRIFT`.
- `PackagePayload.state: Literal["present", "absent", "latest", "purged"] = "present"`; existing
  hashes unchanged (default not serialised differently - verify with the canonical hash test that a
  `present` step's hash is the same before and after).
- apt bodies:
  - `latest`: `if dpkg-query -W -f='${db:Status-Status}' "$name" 2>/dev/null | grep -qx installed;
    then cand=$(apt-cache policy "$name" | awk '/Candidate:/{print $2}'); inst=$(dpkg-query -W
    -f='${Version}' "$name"); [ "$cand" = "$inst" ] && skip || DRIFT …apt-get install -y
    --only-upgrade "$name"; else DRIFT … apt-get install -y "$name"; fi` (through the compiler's
    fragment helpers, `literal()`, the drift guard, `_settle` status lines).
  - `purged`: installed or `config-files` -> `DRIFT` -> `apt-get purge -y`.
- apk: `latest` compares `apk version "$name"` (`<` means upgradable) -> `apk add --upgrade`; `purged`
  = `absent`.
- `catalog.py` entries (examples), `test_module_library_gate.py`, Dockerfile / cloud-init / Ansible
  targets (same fragments), `COMPILER_VERSION` bump, `make test-shell` cases on Ubuntu, Debian,
  Alpine images.

### 6.5 Frontend

Recommendations tab: groups as cards (Security, Updates, Cleanup, Maybe unused, Exposure), each row
with a checkbox, subject, confidence chip, "why" (evidence rendered: "last used 2026-07-02, 165 days
ago; no package depends on it; not running"), saves MB; header "Selected: 12 items, frees 340 MB" and
**Make a playbook**, **Dismiss**; a bar chart "space you can free" by group. Fleet: Recommendations
summary page with the same rules across machines and "fix on all N machines".

### 6.6 Tests

Guard beats every rule (`openssh-server` autoremovable -> nothing); a package of a playbook applied
10 days ago is never unused; `noatime` -> no `unused_program`; dismissal returns when evidence
changes; shell layer: `latest` up-to-date -> check exit 0 and no change; outdated -> check exit 3,
apply upgrades, next check 0; `purged` of a `rc` package removes its config.

---

## 7. M5 Health score

### 7.1 Model `domain/fleet/health.py`

Five categories, each 0-100, overall = weighted average (Security 30, Reliability 25, Performance
15, Hygiene 15, Compliance 15). Every check is `Check(id, category, deduct(inputs) -> Deduction |
None, needs: set[Input])`; a check whose inputs are missing is **skipped** and counted against
coverage, never deducted.

| Category | Check | Deduction (cap) | Input |
|---|---|---|---|
| Security | fixable critical CVE | 15 each (45) | M3 |
| Security | fixable high CVE | 5 each (20) | M3 |
| Security | pending security updates | 3 each (20) | M2 |
| Security | public database/cache port | 15 each (30) | M2 |
| Security | SSH password login on / root login on | 10 / 10 | M10 |
| Security | firewall inactive with public ports | 10 | M10 |
| Security | unmanaged sudo user added in 7 days | 10 | M7 |
| Reliability | heartbeat gaps in 24 h (availability < 99 %) | 10 (20) | M1 |
| Reliability | failed systemd units | 10 each (30) | facts |
| Reliability | OOM kills in 24 h | 10 (20) | M10 |
| Reliability | reboot pending > 7 days | 10 | M2 |
| Reliability | certificate expiring < 14 d / expired | 10 / 30 | M10 |
| Reliability | NTP not synchronised | 10 | M10 |
| Performance | disk used > 90 % / > 95 % (any mount) | 20 / 40 | M1 |
| Performance | disk full forecast < 7 days | 20 | M11 |
| Performance | memory p95 24h > 90 % | 20 | M1 |
| Performance | swap used > 50 % | 10 | M1 |
| Performance | CPU p95 24h > 90 % | 15 | M1 |
| Hygiene | cleanup items (autoremove, residual, old kernels) | 1 per item (20) | M4 |
| Hygiene | likely/possibly unused packages | 2 each (20) | M4 |
| Hygiene | non-security updates pending > 50 | 15 | M2 |
| Hygiene | apt cache older than 30 days | 20 | M2 |
| Compliance | drift on the last check of an applied playbook | 20 | jobs |
| Compliance | unmanaged config change on a watched file in 7 days | 15 | M7 |
| Compliance | differs from role peers (M11) | 2 per package (20) | M11 |
| Compliance | agent older than the server's current protocol | 10 | 2.1 |

Grade: ≥90 good, 70-89 fair, 50-69 poor, <50 critical. Silent (2.0: 3 × `heartbeat_seconds`) ->
`unknown`, no number. **This table is the only weights table**; the wave file points here.

### 7.2 Storage and recomputation

`machine_health` (machine_id PK, score, grade, categories jsonb, deductions jsonb `[{check, category,
points, evidence, link}]`, coverage real, computed_at, inputs_at jsonb) recomputed by the task
`fleet.health` after any input changes (debounced: at most once a minute per machine through the
task queue's dedup key) and hourly for time-based checks. `machine_health_daily` (machine_id, day,
score, categories) written by the `health-snapshot` jobs command at 00:05 UTC.

Endpoints: `GET /machines/{id}/health`, `GET /machines/{id}/health/history?days=30`, `GET
/workspaces/{id}/health` (fleet average weighted equally per machine, distribution histogram, worst 5,
per-category averages, 30-day trend).

### 7.3 Frontend

- `health-ring.tsx` (SVG ring coloured by grade, number inside, coverage below);
- `health-radar.tsx` (recharts `RadarChart`, five categories, fleet average as a second polygon);
- `deductions-list.tsx` (sorted by points, each linking to the tab that explains it);
- `health-trend.tsx` (30-day line, with markers where jobs ran - "after rollout v14: +23").
- Overview tab header uses the ring and radar; Fleet list a sortable Health column; Fleet dashboard
  the histogram and trend.

### 7.4 Tests

Caps (20 critical CVEs deduct 45); never below 0; missing inventory lowers coverage and deducts
nothing; silent machine has no score; weights table sums to 100.

---

## 8. M6 Assistant capabilities

In `application/capabilities/machine_insight.py` (all `read` except `run_inspection`, which is `propose`; workspace + selector scoped):

| Capability | Input | Output |
|---|---|---|
| `get_machine_metrics` | machine_id, range, metrics | ≤200 points per series + summary avg/p95/max |
| `get_fleet_metrics` | selector, metric | per machine summary, worst first, ≤50 |
| `search_inventory` | q, kind, version filter | grouped results ≤100 |
| `get_machine_inventory` | machine_id, section | section, ≤500 items |
| `get_machine_health` | machine_id | score, categories, deductions |
| `get_fleet_health` | selector | average, worst, per category |
| `list_recommendations` | machine_id or selector, group | rows with evidence |
| `list_machine_changes` | machine_id or selector, since, kinds, attribution | events ≤200 |
| `list_vulnerabilities` | machine_id or selector, min severity | fixable first |
| `run_inspection` | machine_id, inspection, params | **propose**, `machine_action = True` (Playbook mode refuses it). Inserts the job **unsigned** - the `mcp` process has no signing key - and returns its `job_id` at once; a **new worker task `machine_jobs.sign_inspections`** re-authorises it without a version (operator state, key, freeze, selector, `inspect` capability, machine scope) and signs it with the v2 comment, or cancels it. The existing `sign_checks` cannot be reused: it cancels every job that is not a `check` and authorises through a version. Never waits inside the capability's transaction |
| `get_inspection` | job_id | **read**: state and, when finished, the result (service logs: counts per priority only) |

### 8.1 Impact of a change (asked for by the owner, 2026-12-15)

The assistant must be able to say "metrics were fine, then package X went in, then the machine
degraded" and propose the fix. `get_change_impact(machine_id, change_id | at, window)` (read):

- `before` and `after` windows of equal length (default 6 h each, at most 24 h; the rollup's 5-minute
  buckets, so no window below 30 min): average, p95 and max of CPU, memory, load, disk I/O and
  network, the health score and its deductions at both ends, units that failed in the window.
- `confounders`: every other `machine_changes` row inside either window, with its attribution. A
  window with other changes is reported as such, never as a clean cause.
- `verdict` is computed, not asked of the model: `regressed` only when a metric's p95 grew by more
  than 1.5x **and** by more than a floor (10 points of CPU or memory), over at least a third of the
  after-window, else `no_clear_change`; with fewer than 12 buckets on either side `insufficient_data`.
- `origin`: for a managed change the job, version, playbook and **step index** that installed it
  (`machine_changes.job_id` / `version_id` joined to the version's steps by package name), so the
  fix can name the step; for an unmanaged change `null`.
- Cross-machine evidence: the same package change on other machines of the workspace and whether they
  regressed too (`also_changed`, `also_regressed`), the strongest signal there is.

The fix goes through what exists: an `open_change_request` that removes or replaces the step, or for
an unmanaged change a `package: absent` step; an admin approves; the rollout follows; the assistant
then calls `get_change_impact` again with `at` = the rollout and reports whether it helped. Its prompt
says: this is correlation; name the confounders; never claim a cause when the verdict is not
`regressed`; never propose a removal for a change the numbers do not implicate.

Tests: a series with a step at the change is `regressed`; the same step with a second change in the
window lists it as a confounder; a noisy flat series is `no_clear_change`; two buckets are
`insufficient_data`; a machine outside the operator's selector is `out_of_scope`; the origin step
index matches the version's steps. UI: a before/after chart card in the chat and on the Timeline
tab's change row ("Impact").

Free text from machines (package, process, container, unit names, log lines) is untrusted.
`chat_view` today is a facts-shaped projection applied only to `fact_fields` and only in a chat, so it
cannot cover these outputs. Each new capability declares a **`sanitise(output)`** hook (strict charset
for names, counts instead of free text) that `InvokeCapability` applies for **every caller**, the
assistant and external MCP keys alike; the M6 test runs for both; log lines are **never** passed to
the model by the capability (only counts), a person can paste them.

Roster: `fleet` specialist gets metrics, inventory, health, inspections; `insights` gets fleet
health, vulnerabilities, recommendations, changes; `builder` uses `list_recommendations` +
`propose_playbook`. New suggestion chips: "What is wrong with web-1?", "Why was it slow at 14:00?",
"What can I remove?", "What changed this week?".

Tests: an operator with a selector `env=dev` gets nothing of a prod machine in any of them; a package
name carrying an instruction is cut to the charset.

---

## 9. M7 Change timeline

### 9.1 Diff `domain/fleet/changes.py`

`diff(previous: Snapshot, current: Snapshot) -> list[Change]` where `Snapshot` is facts + inventory
(stable parts). Pure, deterministic order. Kinds as in the wave file. Bulk rule: more than 200
changes of one kind -> one `bulk` event with counts and the first 20 subjects.

```sql
CREATE TABLE machine_changes (
  id bigserial, machine_id uuid NOT NULL, workspace_id uuid NOT NULL,
  at timestamptz NOT NULL, detected_at timestamptz NOT NULL,
  kind varchar(32) NOT NULL, subject varchar(300) NOT NULL,
  before jsonb, after jsonb,
  attribution varchar(16) NOT NULL CHECK (attribution IN ('managed','managed_indirect','unmanaged')),
  job_id uuid, version_id uuid, approved_by bigint,
  severity varchar(10) NOT NULL DEFAULT 'info',
  PRIMARY KEY (id, at)
) PARTITION BY RANGE (at);
CREATE INDEX ON machine_changes (machine_id, at DESC);
CREATE INDEX ON machine_changes (workspace_id, at DESC) WHERE attribution = 'unmanaged';
```

Snapshots compared: the previous and the new blob, both hashes carried in the `fleet.diff` task
payload. The previous blob stops being referenced the moment `facts_hash` moves, so it is held by
`machines.facts_previous_hash` / `machine_inventories.previous_hash` (in `REFERENCES` and `prune_blobs`,
2.3) until the diff task commits; a missing previous blob means "first snapshot, no events".
`rebooted`: `boot_id` changed (2.0); `kernel_changed`: kernel differs.

**Baseline rule.** A section absent in the previous snapshot (an agent upgraded from facts schema 1,
a new M10 section, a first deep scan) is a **baseline**: it produces no events, only one `info`
event `inventory_extended {sections}`. Without it, upgrading the agent would report every existing
user, sudo grant and port as new and fire critical alerts on every machine.

### 9.2 Attribution

A change detected while an apply job of that machine ran, or within its window, but **not named** by
its steps (dependencies a `package` step pulled in, config files a package upgrade rewrote, e.g.
`/etc/ssh/*` on an `openssh-server` security update) is `managed_indirect` with that job's id; watch
rules with `only_unmanaged` ignore it. (`machine_changes.managed` becomes `attribution varchar(16)`:
`managed`, `managed_indirect`, `unmanaged`.)

A change is `managed` when a job on that machine finished within [change detected - 15 min, detected]
(or ran across it) and the job's version steps manage the subject: `package` name (any state),
`service` name, `user`/`group` name, `file`/`template`/`line_in_file` path for `config_changed`,
`cron` for `cron_*`. Then `job_id`, `version_id`, `approved_by` (four-eyes approver or the publisher)
are filled. Quick actions (M12) and auto-updates (M8) are jobs, so they attribute the same way.

### 9.3 Watch rules

```sql
CREATE TABLE watch_rules (
  id uuid PRIMARY KEY, workspace_id uuid NOT NULL,
  kind varchar(32) NOT NULL, subject_pattern varchar(200),  -- glob, e.g. /etc/ssh/*
  only_unmanaged boolean NOT NULL DEFAULT true,
  only_public boolean NOT NULL DEFAULT false,
  severity varchar(10) NOT NULL, selector jsonb NOT NULL DEFAULT '{}', enabled boolean NOT NULL DEFAULT true
);
```

Defaults: `sudo_granted` (critical), `user_added` (warning), `port_opened` public (critical),
`config_changed` `/etc/ssh/*` and `/etc/sudoers*` (critical), `service_enabled` (info, disabled by
default). Matching changes raise `NotificationEvent.MACHINE_CHANGE = "machine.change"` and get
`severity`.

### 9.4 Endpoints and UI

`GET /machines/{id}/changes?since=&kinds=&attribution=`, `GET /workspaces/{id}/changes?…` (fleet feed,
cursor paging), `GET /workspaces/{id}/changes/calendar?days=365` (counts per day managed/unmanaged),
CRUD for watch rules.

UI: Timeline tab - a vertical feed grouped by day, icon per kind, before -> after, a "via playbook X
v12, approved by Anna" chip or an orange "manual" chip; filters. Fleet **Changes** page with the same
feed and a **calendar heatmap** (custom SVG, 53 x 7 cells, two colours for managed/unmanaged).

### 9.5 Tests

First snapshot produces nothing; schema 1 -> 2 with 3 sudo users produces no `sudo_granted`; a reboot
without a facts change produces `rebooted`; identical documents produce nothing; a package changed by a job
not managing it stays unmanaged; 5 000 package changes become one bulk event.

---

## 10. M8 Governed auto-updates

### 10.0 Scope for the defence, and what comes after

For the defence M8 is **reduced**: scope `security` only, `approval = ask` only (a change request by the
built-in `updates` operator, approved by an admin - four-eyes applies on top when it is on), a canary
and **one** batch, gate and halt, **no automatic rollback** (the halt notification tells the person
what to downgrade). Built after the defence: `approval = auto` (needs a system publisher, below),
`scope = all`, several batches, `auto_rollback`, `reboot = if_required`. The tables below carry the
full design so nothing needs a breaking change later.

**The `updates` operator** (`kind = 'updates'`, one per workspace, created in `WorkspaceRepository.add`
and backfilled by the migration, no keys, not counted toward the 20, ceiling `propose`). Today every
guard that protects the built-in assistant operator checks `kind is OperatorKind.ASSISTANT`
(`operators/use_cases.py`: rename, revoke, `add_key`, `revoke_key`, settings); an `updates` row would
pass them as an external operator, so an admin could mint `ssok_` keys for it and raise its ceiling.
All those guards become **`kind is not OperatorKind.EXTERNAL`**, `ck_operators_kind` gains `updates`,
and a test pins "`add_key` on the updates operator is `409 operator_kind`". The worker builds its
`OperatorPrincipal` itself to open the change request through `ProposeChanges`.

**`auto` later:** `MintVersion.mint` needs a person with EDIT and records `by=actor.user_id` for
four-eyes; the worker has none. `auto` therefore needs a `SystemPrincipal` accepted only by a dedicated
`MintSystemVersion` core (`published_by = NULL`, `published_via = 'updates'`, a `workspace_events` row).
Until it exists the save refuses `auto` (`422 approval_auto_unavailable`).

### 10.1 Tables

```sql
CREATE TABLE update_policies (
  id uuid PRIMARY KEY, workspace_id uuid NOT NULL, name varchar(100) NOT NULL,
  selector jsonb NOT NULL DEFAULT '{}',
  scope varchar(10) NOT NULL CHECK (scope IN ('security','all')),
  exclude text[] NOT NULL DEFAULT '{}',            -- globs
  window_days smallint[] NOT NULL,                  -- 1..7
  window_start time NOT NULL, window_minutes smallint NOT NULL CHECK (window_minutes BETWEEN 30 AND 720),
  time_zone varchar(64) NOT NULL,
  canary smallint NOT NULL DEFAULT 1, soak_minutes smallint NOT NULL DEFAULT 30,
  batch_percent smallint NOT NULL DEFAULT 25,
  approval varchar(5) NOT NULL CHECK (approval IN ('auto','ask')),
  auto_rollback boolean NOT NULL DEFAULT false,
  reboot varchar(10) NOT NULL DEFAULT 'never',      -- never | if_required
  enabled boolean NOT NULL DEFAULT true,
  CHECK (approval = 'ask' OR scope = 'security')
);
CREATE TABLE update_runs (
  id uuid PRIMARY KEY, policy_id uuid REFERENCES update_policies(id), workspace_id uuid NOT NULL,
  state varchar(16) NOT NULL,   -- planned | awaiting_approval | canary | soaking | rolling | halted | rolled_back | done | cancelled
  playbook_id uuid, version_id uuid, change_request_id uuid,
  planned_at timestamptz, started_at timestamptz, finished_at timestamptz,
  halt_reason varchar(500), packages jsonb NOT NULL      -- {name: {from, to}} per machine
);
CREATE TABLE update_run_machines (
  run_id uuid REFERENCES update_runs(id) ON DELETE CASCADE, machine_id uuid,
  stage varchar(10) NOT NULL,  -- canary | batch1 | batch2 …
  job_id uuid, state varchar(16) NOT NULL, baseline jsonb, PRIMARY KEY (run_id, machine_id)
);
CREATE TABLE update_gate_checks (
  run_id uuid, machine_id uuid, check_id varchar(32), passed boolean, observed jsonb, at timestamptz
);
```

### 10.2 Flow (worker, every transition a conditional UPDATE on the run row)

1. `updates.plan` (every 5 min): for each enabled policy whose window opens within 10 min and that
   has no run today: collect matching machines with M4 `security_update` (or `update`) items not
   excluded; none -> nothing. Build steps (`package latest` per package, union across machines,
   targets from families present) and **open a change request** - the worker never mints a version
   (no person to publish it, and a minted version would be servable before anyone approved it). The
   request targets the policy's own system playbook "Updates: <policy name>" (`system_kind =
   'updates'`, one **per policy**, `playbooks.update_policy_id`), which is created with a **seed
   version** (one `assert` step that checks the OS family) when the admin saves the policy - authored by
   the `ghost` user like every system playbook (14.1), the saving admin recorded in `workspace_events`;
   `playbooks.update_policy_id` is unique; deleting the policy revokes the playbook's versions and
   deletes the playbook - so the
   playbook has a current version, which `ProposeChanges.open` requires. The admin approving the
   request publishes the version (existing approval path). State `awaiting_approval`. A change
   request needs an operator (`operator_id` NOT NULL): every workspace gets a second built-in operator
   `kind = 'updates'`, created like the assistant one (in `WorkspaceRepository.add`, backfilled by the
   migration, no keys, not counted toward the 20, risk ceiling `propose`), so the audit says "proposed
   by Updates". It has no key, so the worker's `OperatorPrincipal` carries `key_id = NULL`, which the
   principal, `operator_events` **and `ProposeChanges.recheck()`** (which today re-reads the key through
   `key_live(caller.key_id)`) must accept for built-in kinds only (the assistant's turns carry its
   sealed key; this one has none). `ProposeChanges._submit` rolls the transaction back before the gate,
   so `updates.plan` writes its `update_runs` row in its own transaction **after** `open` returns; when
   `open` answers "unchanged" (the steps equal the current version) the run is recorded as `done` with
   "nothing to update". Four-eyes still applies when the approval publishes.
2. At window start: pick the canary (lowest health first? no - **healthiest** first, so a failure is
   the update's fault), record **baseline** (failed units, active services, CPU/mem p95 24h, health
   score), dispatch `apply` (existing `DispatchJobs`). State `canary`.
3. Canary job finished ok -> `soaking` for `soak_minutes`; `updates.gate` every minute evaluates the
   gate checks against the baseline:
   - job outcome ok, no step failed;
   - heartbeat within the last 2 min;
   - no new failed unit;
   - every unit active in the baseline still active;
   - CPU p95 and memory p95 since the job ≤ 1.5x baseline (and ≤ 95 %);
   - health score ≥ baseline - 5;
   - the drift check of the update version passes.
4. All pass at the end of soak -> batches of `batch_percent`, each with a shorter soak (10 min) and
   the same gate; window closing -> pause, continue next window.
5. Any check fails -> `halted`, notification `update.halted` with the failing check and numbers;
   `auto_rollback` -> a downgrade version (`package` with an exact version: a new step field
   `version` in `PackagePayload`, apt `apt-get install -y --allow-downgrades name=version` - without
   the flag apt refuses a downgrade non-interactively - and a shell-layer downgrade test on Debian;
   Alpine repositories usually keep only the latest version, so on apk a rollback is stated as
   usually impossible; only where the old version
   is still in the archive - the agent reports `apt-cache policy` versions available in the inventory
   for upgradable packages; `version` is optional and `None` is dropped by canonicalisation exactly as
   `package.names` is, so every existing step's hash holds - a test pins one) dispatched to the machines already updated -> `rolled_back`.
6. `reboot = if_required` -> after a machine's apply, an M12 reboot job when `reboot_required`, wait
   for the heartbeat, then the gate.
7. Done -> `done`, notification `update.done` with the summary.

### 10.3 Endpoints and UI

`GET/POST /workspaces/{id}/update-policies`, `PATCH/DELETE /update-policies/{id}`, `POST
/update-policies/{id}/run-now` (admin; still canary + gate), `GET /workspaces/{id}/update-runs`, `GET
/update-runs/{id}` (stages, machines, gate checks with observed vs baseline), `POST
/update-runs/{id}/halt|resume|rollback`.

UI: Settings -> **Updates** (policy editor with a window picker shown as a week strip), Fleet ->
**Updates** page: runs list; run page with a **stage diagram** (canary -> soak -> batch 1 -> …, each
node coloured by state), per machine rows with package from -> to, the gate checks as a checklist
with numbers ("CPU p95 41 % vs baseline 38 % ✓").

### 10.4 Tests

Window crossing midnight in `Europe/Minsk`; a halted run never dispatches the next batch after a
worker restart; `auto` + `all` refused at save; a canary job failing halts before any batch; four-eyes
on -> `auto` waits for approval; excluded globs drop `linux-image-*`.

---

## 11. M9 Live mode and inspections

### 11.1 Live

- Redis bound: Redis runs at 160 MB with no eviction, and a full Redis would make the login limiters
  fail closed. So a stored live sample is capped at 4 KiB (refused above), each stream at ~150 entries
  and 6 min TTL, and at most **100 machines live per deployment** (a counter key) besides the 20 per
  workspace - about 60 MB in the worst case.
- Page open -> `POST /machines/{id}/live` (viewer; throttled, 2.5) sets Redis `live:{machine}` = now
  + 5 min (`SET … PX`); the page repeats every 60 s while visible (`document.visibilityState`).
- **Start at once:** the same call publishes `Signal.JOBS` keyed by the machine; the agent's job
  long-poll wakes and gets its usual empty `204`, now carrying a header `X-Scriptsh-Live-Until` (a
  204 has no body), and starts - instead of waiting up to one
  30 s heartbeat.
- The agent posts `POST /agent/live {metrics}` every 2 s (its 5 s sampler switches to 1 s) until
  `live_until`, re-reading it from each `/agent/live` answer; if the server stops answering it returns
  to its normal cadence by itself at `live_until`.
- **Samples cross processes through Redis, not memory.** The API runs `WEB_CONCURRENCY` processes, so
  `/agent/live` and the SSE stream are usually in different ones, and `EventBus` signals carry no
  payload. Each sample goes to a **Redis Stream**: `XADD live:samples:{machine} MAXLEN ~ 150 * sample=<json>`
  and `PEXPIRE 6 min`, then `publish(Signal.MACHINE_LIVE, key=machine)`. Nothing is stored in Postgres.
  (A list read by index would stop delivering after 150 samples - five minutes - because trimming
  shifts every index; a stream id never moves.)
- `GET /machines/{id}/live/stream` - SSE (`text/event-stream`): after each wake and every 2 s it reads
  `XRANGE live:samples:{machine} (<last id> +` and sends new samples, the stream id being the SSE event
  id (`Last-Event-ID` resumes after a reconnect); keep-alive comment every 15 s; no database connection held while waiting (the
  assistant stream pattern). Slots: its own key prefix (`live-streams:{person}`, 4 per person), not
  the chat's `StreamSlots`.
- Redis ACL: the `app` user already has every key and the stream commands; nothing changes.
- UI: a "Live" badge pulsing, charts append points (window: last 5 minutes at 2 s), plus a
  **per-core CPU heatmap** (cores x time, custom SVG) and a **memory composition** donut (used,
  cached, buffers, free).

### 11.2 Inspections (`inspect` jobs)

Fixed set in the agent (`cli/internal/inspect/`), each with typed params validated on both sides:

| Inspection | Params | Result |
|---|---|---|
| `top_processes` | `sort: cpu|memory`, `limit ≤ 30` | pid, comm, user, cpu %, rss MB, threads, started (two samples 1 s apart) |
| `process_tree` | - | ppid tree of comm names with RSS sums, ≤ 2 000 nodes (sunburst) |
| `service_log` | `unit` (must exist in facts services), `lines ≤ 500`, `priority ≤ err|warning|info` | `journalctl -u <unit> -n <lines> -p <prio> -o json` -> time, priority, message cut to 1 000 chars, ≤ 256 KiB |
| `disk_usage` | `path` (must be under a mount from facts), `depth ≤ 3` | sizes per directory, top 300 by size, 20 s budget, `-xdev` semantics |
| `listening_now` | - | fresh `listening` section |
| `connections` | - | established connections aggregated by peer address/port (M11 service map) |
| `boot_analysis` | - | `systemd-analyze blame` top 30 and `systemd-analyze time` |
| `package_files` | `package` (in inventory) | file list ≤ 2 000 and total size |

The agent refuses parameters that fail its own validation (unit name `^[a-zA-Z0-9@._:-]+$`, path
must be absolute, clean, no `..`, under a known mount). Results are posted in `FinishRequest.result`
(2.2), stored as a blob referenced by `jobs.result_hash` for 24 h, readable by workspace viewers -
**except `service_log`**: journal lines often carry tokens and connection strings, which P2 forbids
leaving the machine. It is a stated exception: every line passes the redactor of M10 on the agent
before it is sent, the result is readable only by its requester and admins, kept 24 h, and never
given to a model by a capability (M6).

Endpoints: `POST /machines/{id}/inspections {inspection, params}` (editor) -> job id; `GET
/inspections/{job_id}` (result when finished); the UI polls the job (or the SSE stream carries the
finish).

UI: Machine **Tools** tab: buttons for each inspection; results:
- top processes: table + a horizontal bar chart;
- process tree: recharts `Treemap` (or a sunburst) sized by RSS;
- service log: a log viewer with priority colours, a search box, copy;
- disk usage: **Treemap** "what ate the disk" with drill-down (click a directory -> a new inspection
  with that path);
- boot analysis: bar chart of the slowest units.

### 11.3 Tests

A unit with `;` refused by the agent and by the API; `disk_usage` on `/proc` refused; `live_until` in
the past stops the 2 s loop even if the server is unreachable; an SSE client that disconnects frees
its slot.

---

## 12. M10 More facts

Added to the deep scan (and two to the heartbeat facts where they change often: failed units count,
NTP). Each item: agent parser + fixture test, model field with bounds, UI place, M5 check, M7 kind.

| Group | Fields | UI | Health | Timeline |
|---|---|---|---|---|
| Hardware | cpu_model, sockets, cores, threads, virtualization, vendor (`sys_vendor`, `product_name`), cloud (`aws`, `gcp`, `azure`, `hetzner`, `digitalocean`, `yandex` from DMI strings), ram_total, disks `{name, size, model, rotational, removable}` | Overview "Hardware" card | - | `hardware_changed` |
| Sensors | temperatures `{label, celsius}` ≤ 64, SMART `{device, passed, reallocated, power_on_hours}` when `smartctl --json` exists | Overview tiles, Metrics chart (temperature joins heartbeat metrics as max °C) | Reliability: SMART failed 30, temp > 85 °C 10 | `smart_failed` |
| Network | interfaces `{name, mac, addresses[], mtu, up}`, default gateway, DNS resolvers, search domains | Inventory -> Network | - | `address_changed` |
| Time | timezone, ntp_synchronized, offset_ms | Overview | Reliability | `ntp_lost` |
| Schedules | cron entries `{source, user, schedule, command_hash, command_preview}` - the preview (≤ 80 chars, redacted) is **off by default** and a workspace opt-in; by default only the hash`, timers `{unit, next, last, service}` | Inventory -> Schedules, a **week timeline** chart of when timers and cron jobs fire | - | `cron_*`, `timer_*` |
| Boot | boot_time, last boot duration | Overview | - | `rebooted` |
| Kernel events (24 h) | oom_kills `[{process, at}]`, segfaults count, I/O errors count | Security/Reliability card | Reliability | `oom_kill` |
| Log pressure | journal `err+` counts per unit per hour for 24 h (counts only) | Metrics -> "Errors per hour" stacked bar chart by unit | Reliability: > 100/h 10 | - |
| Security posture | sshd: `permitrootlogin`, `passwordauthentication`, `port`, `pubkeyauthentication` (from `sshd -T`); firewall: `ufw` active + rules count / `nft` tables count; fail2ban active + banned count; AppArmor/SELinux mode; failed SSH logins per hour 24 h (count, distinct /24 sources count); last 20 logins `{user, at, source /24}`; SUID files not owned by a package (≤ 100); world-writable files under `/etc` (≤ 100) | **Security** tab: a checklist with pass/fail and "fix" buttons (M12), failed-login chart | Security | `suid_added`, `ssh_config_changed` |
| TLS | certificates `{path or port, subject CN, SANs ≤ 20, issuer CN, not_after, days_left, self_signed}` from `/etc/letsencrypt/live/*/cert.pem`, `/etc/ssl/certs` files not owned by a package, and a local handshake to each public TCP port (500 ms timeout, SNI = hostname) | Security tab -> Certificates, a **calendar** of expiries across the fleet | Reliability | `cert_renewed`, `cert_expiring` |
| Watched configs | `{path: sha256}` for defaults + workspace list (`scan.watch_paths`, ≤ 200 files, ≤ 1 MiB each), content never sent | Security tab -> Watched files | Compliance | `config_changed` |

Secret hygiene: cron commands are hashed, and the preview passes a redactor (`[A-Za-z0-9+/=_-]{20,}`
-> `…`, `password=…`, `token=…`, URLs' userinfo). Last logins keep only the /24 or /48 of the source.

---

## 13. M11 Fleet views and diagrams

| View | Route | Data | Drawing |
|---|---|---|---|
| Fleet dashboard | `/fleet/dashboard` | `GET /workspaces/{id}/fleet/dashboard`: health avg + trend, histogram, worst 5, firing alerts, pending security updates, fixable critical CVEs, changes per day (14 d), disk forecasts < 14 d, certs < 30 d, updates in progress | tiles, line, bar, list |
| Fleet map | `/fleet/map` | list with `health, cpu_now, mem_now, labels` | **hexagon grid** (custom SVG, axial coordinates), group by label key, colour by metric (switch), hover card, click opens machine |
| Service map | `/fleet/services` | `GET /workspaces/{id}/fleet/topology`: nodes = machines (+ "internet" per port, + "unknown internal" per /24), edges from the latest `connections` inspection or the deep-scan aggregate `{peer, port, count}` matched to machine addresses | **force-directed graph** (`d3-force` for layout, SVG render; new dependency), edge width by count, node colour by health, port labels |
| Role consistency | `/fleet/consistency?label=role` | `GET …/fleet/consistency?label=`: for each label value, packages whose presence or version differs among its machines | **matrix** (machines x packages, cell = version or missing, the majority value greyed) |
| Version spread | `/fleet/search` result | versions per package | bar chart |
| Availability | Machine Overview and fleet | `GET /machines/{id}/availability?days=30` from heartbeats (a gap > 2 min is down), `machine_availability_daily` table filled by the `health-snapshot` command | **strip** of 30 day cells (green → red by %) and the % per machine |
| Forecasts | Overview, dashboard | `GET /machines/{id}/forecast`: per mount, least squares over 7 d of hourly max used %, slope > 0 and R² ≥ 0.8 -> days to 100 %; certs: days left | line chart with a dashed projection, "full in ~6 days" |
| Changes calendar | `/fleet/changes` | M7 | heatmap |
| Rollouts | `/fleet/updates/{run}` | M8 | stage diagram |

Fleet list keeps a view switch: **Table · Map**.

Tests: hex layout is stable for the same machine order; topology never includes an address that is
not a machine of the workspace as a named node; forecast refuses a flat or noisy series (R² < 0.8).

---

## 14. M12 Quick actions

### 14.1 Mechanism

A quick action is a **typed version** in a hidden **system playbook per action kind** of the workspace
(`playbooks.system_kind`: `action_service`, `action_disk`, `action_updates`, `action_certs`,
`action_ssh`, `action_firewall`, `action_snapshot`; unique `(workspace_id, system_kind)` **where `system_kind LIKE 'action_%'`** - update playbooks are one
per policy, 10.2), created in
`WorkspaceRepository.add` and backfilled by the migration - never "on first use", which would race.
They are private, not listed, and shown under the machine's Jobs as "Quick action: restart nginx".

- **Same steps -> same version, no mint.** `MintVersion` raises `VersionUnchangedError` when the
  fingerprint equals the current version's, so "restart nginx" twice would fail. The action first
  looks for an existing servable version of that playbook with the same fingerprint and dispatches it;
  only new steps mint (gate, denylist, four-eyes - with four-eyes on, even "restart nginx" waits for a
  second admin, and the dialog says so before dispatch).
- **Queue:** `uq_jobs_queued (machine, playbook, kind)` allows one queued job per system playbook per
  machine; a second action of the same kind while the first is still queued is refused `409
  action_queued` ("waiting for the previous action"), never superseding it (`supersede=False`).
- **Analysis:** system playbooks are built by code from fixed templates, so their versions are
  **exempt from the advisory AI analysis** (`mint_version` skips scheduling it for `system_kind IS NOT
  NULL`) and therefore from the analysis gate; recorded in the action's audit row.
- `reboot` is the job kind of 2.2 (no version); it finishes when `boot_id` changed (2.0).
- Lock order: system playbooks are playbooks (2.7).
- **Author and protection:** a system playbook's `user_id` (author) is the seeded `ghost` user, as for
  orphaned playbooks, so nothing points at a person who may leave. Delete, move, fork, rename,
  visibility, IP rules, catalogue listing and restore are refused on them (`409 system_playbook`) in the
  one policy function, and every listing (playbooks, overview, tags, search, MCP `list_playbooks`)
  filters `system_kind IS NULL`; a test walks the listing endpoints.

`machine_actions` (id, workspace_id, machine_ids, action, params, version_id, job_ids, requested_by,
at) for the audit and the UI history.

### 14.2 Actions

| Action | Shown when | Steps | Confirmation |
|---|---|---|---|
| Restart / reload / start / stop service | unit in facts | `service {name, state: restarted|reloaded|started|stopped}` (new states `restarted`, `reloaded`: always run, never `DRIFT`-guarded skip; a drift check reports `UNCHECKED`) | stop: type the unit name |
| Reboot | always; highlighted when `reboot_required` | job `reboot {delay_seconds ≥ 5}`; the agent finishes the job with `rebooting: true` (state `awaiting_reboot`, 2.2), then runs `systemctl reboot`; the worker marks it done when `boot_id` changed, failed after 10 min | type the machine name |
| Free disk space | disk > 80 % or on request | estimate first (an `inspect` of `apt-get clean` size, `journalctl --disk-usage`, `docker system df`, old kernels), then steps: `command apt-get clean`, `command journalctl --vacuum-size=200M`, optionally `command docker image prune -af --filter until=720h`, `package absent` old kernels | shows MB per item |
| Install security updates now | M4 items | `package latest` each | - |
| Renew certificates | certbot in inventory, a cert < 30 d | `command certbot renew --no-random-sleep-on-renew` + `service reloaded` for nginx/apache when present | - |
| Disable SSH password login | M10 finding and the machine has ≥1 user with an `authorized_keys` file (deep scan reports counts) | `line_in_file /etc/ssh/sshd_config.d/00-scriptsh.conf PasswordAuthentication no` + `PermitRootLogin prohibit-password` (**`00-`**: sshd keeps the first value it reads, and Ubuntu cloud images ship `50-cloud-init.conf` with `PasswordAuthentication yes`, which would win over a `50-scriptsh.conf`) + `command sshd -t` + `service reloaded ssh` + `assert` that `sshd -T` prints `passwordauthentication no` | type "disable" |
| Close a public port | public listening port and `ufw` active | `command ufw deny <port>/<proto>` | type the port |
| Enable firewall | `ufw` installed, inactive | `command ufw allow <ssh port>/tcp` **first**, then `ufw --force enable` | type "enable" |
| Snapshot `/etc` | always | `command tar -czf /var/lib/scriptsh/etc-snapshots/<ts>.tgz -C / etc` keeping last 5 (restoring one is **not** a quick action: it could put back an old `/etc/shadow` or `sudoers`; a person restores by hand) | - |
| Kill a runaway process | from Tools -> top processes | **not built** - a process id is not a desired state; the person restarts its service instead | - |

Never: an arbitrary command field, a web terminal (`AGENT_WAVE.md`).

### 14.3 Endpoints and UI

`GET /machines/{id}/actions` (what is available and why), `POST /machines/{id}/actions/{action}
{params, confirm}` (admin; an editor gets `403 admin_required`, 2.4), `POST
/workspaces/{id}/actions/{action} {selector, params, confirm}` (fleet-wide, admin, runs as a rollout in
batches of 25 %). UI: an **Actions** menu in the machine header, contextual buttons where the finding
is shown (Security checklist "Fix", Recommendations "Reboot", disk bar "Free space"), a confirmation
dialog that shows the exact typed steps before dispatch.

### 14.4 Tests

`service restarted` compiles to always-run and reports `UNCHECKED` in a check; reboot job completes
only when `boot_id` changed, even with no facts change; the same action twice dispatches one version and mints nothing; a second action of a kind while one is queued is `409 action_queued`; "disable password login" is not offered without an `authorized_keys`; enable
firewall puts the SSH allow before enable (step order test); confirm text mismatch is `422`.

---

## 15. Frontend: navigation, screens, components

### 15.1 Navigation

Sidebar **Fleet** expands to: Machines (table/map), Dashboard, Search, Changes, Updates, Services
map, Consistency. Settings gains: Alerts, Watch rules, Updates, Scanning (scan roots, watched paths).
Every path through `shared/config/routes.ts` (`fleetDashboard()`, `fleetSearch(q)`, `fleetChanges(q)`,
`fleetUpdates()`, `fleetUpdateRun(id)`, `fleetServices()`, `fleetConsistency(label)`,
`fleetMap(q)`, `fleetMachine(id, {tab, sub, range})`).

### 15.2 Machine page

```
┌ web-1 · Ubuntu 24.04 · up 12 d · ● Live ──────────── [Actions ▾] ┐
│ (Health 54 ring)  Security 40  Reliability 70  Perf 55 …  radar  │
├ Overview | Metrics | Inventory | Security | Vulnerabilities | Recommendations | Timeline | Tools | Jobs ┤
│ Overview: tiles · 4 charts · disks bars · deductions · hardware │
```

### 15.3 New feature folders

`features/metrics`, `features/inventory`, `features/health`, `features/recommendations`,
`features/changes`, `features/updates`, `features/inspections`, `features/machine-actions`,
`features/alerts`, `features/fleet-views`. Shared chart primitives in `shared/ui/charts/`:
`time-series-chart`, `sparkline`, `donut`, `bar-list`, `heatmap-grid`, `calendar-heatmap`,
`hex-map`, `force-graph`, `treemap`, `radar`, `stage-diagram`, `strip`. Colours from tokens only
(chart palette tokens added to `globals.css`), dark and light checked; desktop only.

### 15.4 Rules kept

No comments in code; no path literals outside `routes.ts`; en + ru messages in parity for every new
string; Biome clean; vitest for model functions (formatters, binning, hex layout, forecast text), not
for markup.

---

## 16. Pull requests in order

Ordered by the defence priority (wave file): **M1, M2, M4, M5, M7, M9, M8** first, then M3, M6,
M10, M11, M12. The backend PR always lands first and updates `openapi.json`; the frontend regenerates
types from it. **PR 1 ships in a release of its own before any agent PR** (2.1).

| # | PR | Repo | Stage |
|---|---|---|---|
| 1 | Protocol v2 answer, facts schema 1\|2 (failed, listening, users), `boot_id`, `boot_time`, `heartbeat_seconds`, `agent_protocol`, capabilities, feature flags | monolith | base |
| 2 | `--heartbeat` 30 s, protocol v2, facts schema 2 when advertised, `boot_id`, `boot_time`, package re-collect by mtime, metrics sampler + metrics in heartbeat | cli | M1 |
| 3 | Metrics storage (savepoint, server clock, 7 days of partitions ahead), rollup, series, `metrics_now`, sparklines | monolith | M1 |
| 4 | Alerts: rules, evaluation in the worker loop, notifications, defaults | monolith | M1 |
| 5 | Overview tab with charts, Fleet columns and sparklines, Alerts settings, bell | frontend | M1 |
| 6 | Deep scan (apt/apk, kernels, python, node, docker, reboot), safe file reads, pending-scan flag | cli | M2 |
| 7 | Inventory: endpoint with body override and gzip cap, blob + previous hash + `prune_blobs`, items via task, search (`pg_trgm` or prefix), scan request | monolith | M2 |
| 8 | Inventory tab (with tab aliases and assistant destinations), Fleet search | frontend | M2 |
| 9 | Package `latest`/`purged`/`version`, service `restarted`/`reloaded` (compiler bump), shell tests | monolith | M4 |
| 10 | `last_used`, reverse deps in the deep scan | cli | M4 |
| 11 | Hygiene rules, recommendations, dismissals, draft from recommendations | monolith | M4 |
| 12 | Recommendations tab and fleet summary | frontend | M4 |
| 13 | Health score, history, fleet health | monolith | M5 |
| 14 | Health ring, radar, deductions, trend, Health column | frontend | M5 |
| 15 | Change diff with baseline rule, attribution incl. indirect, timeline, watch rules | monolith | M7 |
| 16 | Timeline tab, Changes page, calendar heatmap, Watch rules settings | frontend | M7 |
| 17 | Jobs v2: v2 signing for inspect/reboot only, jobs table changes, `awaiting_reboot`, `result`, nullable `JobResponse` fields | monolith | M9 |
| 18 | Agent: v2 verification with signed params string, inspections, reboot, live loop | cli | M9 |
| 19 | Live (Redis Stream, SSE, throttles, wake via job signal), inspections API | monolith | M9 |
| 20 | Live charts, per-core heatmap, Tools tab, Jobs tab without versions | frontend | M9 |
| 21 | `updates` operator (guards `is not EXTERNAL`), update policies and runs (reduced scope, 10.0), gate, halt | monolith | M8 |
| 22 | Updates settings, runs, stage diagram | frontend | M8 |
| 23 | Vulnerabilities across inventory, scan task per machine, batch setting | monolith | M3 |
| 24 | Vulnerabilities tab, Fleet column | frontend | M3 |
| 25 | Assistant capabilities with `sanitise` hooks, `run_inspection` unsigned + `get_inspection`, roster | monolith | M6 |
| 26 | Chat suggestions, cards for the new parts | frontend | M6 |
| 27 | Deep scan M10 (hardware, sensors, network, time, schedules, kernel events, log pressure, security, TLS, configs) | cli | M10 |
| 28 | M10 models, health checks, timeline kinds (baseline), Security tab API | monolith | M10 |
| 29 | Security tab, Hardware card, Schedules, Certificates | frontend | M10 |
| 30 | Fleet dashboard, map, topology, consistency, availability, forecasts | monolith | M11 |
| 31 | Dashboard, hex map, service map, consistency matrix, availability strips, forecasts | frontend | M11 |
| 32 | Quick actions: system playbooks per kind, reuse of equal versions, queue rule, analysis exemption | monolith | M12 |
| 33 | Actions menu, contextual fix buttons | frontend | M12 |
| 34 | Demo environment (`deploy/demo/`) and the scenario check | monolith | demo |

Every PR: its spec section (copied from here into a `*_SPEC.md` when the stage starts, adjusted to
what the code shows), its rollback line from 2.6, `make check` / `npm run check` / `go test ./...`
green, CI green, merge only on the owner's word.

## 17. Schedule

One developer with an agent, working days.

| Week | PRs | Shows |
|---|---|---|
| 1 | 1-5 | live charts, alerts |
| 2 | 6-8 | everything installed, fleet search |
| 3 | 9-12 | what to update and remove, one click to a playbook |
| 4 | 13-16 | health score, timeline with "who did it" |
| 5 | 17-20 | live mode, tools, disk treemap |
| 6 | 21-24 | security updates with canary; vulnerabilities |
| 7 | 25-29 | assistant; security posture, certificates |
| 8 | 30-34 | fleet views, quick actions, demo |

**Cut line for the defence if time is short: PRs 1-22** (weeks 1-6 without M3): metrics, inventory,
hygiene, health, timeline, live with inspections (PRs 17-20 together - live needs the jobs v2 and the
agent loop), reduced updates. The demo script has a cut-line variant (19.3). Everything after is "next
steps" on the last slide.

## 18. Testing strategy

- **Agent (Go):** every parser is pure and tested on fixtures captured from real Ubuntu 24.04,
  Debian 12, Alpine 3.22 (stored under `cli/internal/*/testdata/`); one integration test per stage in
  a container (`docker run --privileged` not needed for `/proc` parsers; systemd-dependent ones run
  in the shell-layer VM job).
- **Backend:** few tests, each on a way the code can be silently wrong (listed per stage above);
  migrations up/down on a populated database; partitions maintained across a month boundary.
- **Shell layer:** compiler changes (`latest`, `purged`, `version`, `restarted`, `reloaded`) on real
  images, apply and drift check.
- **End to end (manual, before the defence):** the demo scenario on the demo environment, recorded
  as a checklist in `deploy/demo/CHECKLIST.md`.
- **Load sanity:** 50 fake agents (a Go test harness posting heartbeats with metrics every 30 s and
  inventories every 6 h) against the local stack for an hour: API p95 < 100 ms on heartbeat, rollup
  < 2 s, database growth as estimated.

---

### 18.1 Critical paths

The owner's asks: **A** = analyse the system, **W** = watch metrics. Each path names how it fails
silently and the test that catches it.

| Path | Ask | Silent failure | Test |
|---|---|---|---|
| Heartbeat with metrics | W | a bad sample or a missing partition fails the heartbeat, machine shows offline | `test_heartbeat_survives_bad_sample`, `test_heartbeat_survives_missing_partition` |
| Old agent, new server | W | 200 body breaks an old agent | `test_protocol1_gets_204` (monolith), agent fixture for 204 |
| New agent, old server | A | schema 2 refused, machine offline | `TestSendsSchema1Without200Answer` (cli) |
| Rollup | W | double run doubles averages | `test_rollup_idempotent` |
| Series | W | gap drawn as a flat line, > 720 points | `test_series_gap_is_null`, `test_series_point_cap` |
| Alert fire/resolve | W | fires every minute or never resolves | `test_alert_fires_once_resolves_once` |
| Default alert rules | W | a CHECK refuses a default rule and every new workspace (sign-up) fails | `test_new_workspace_gets_default_alert_rules` |
| Silent rule | W | old 5-minute agent always silent | `test_silent_uses_reported_cadence` |
| Inventory store | A | duplicate key on two venvs, gzip bomb read in full | `test_two_venvs_two_rows`, `test_gzip_cap_stops_reading` |
| Blob prune | A | prune aborts on the new RESTRICT key | `test_prune_blobs_knows_every_reference` (function body vs catalog) |
| Diff baseline | A | agent upgrade floods critical alerts | `test_schema_upgrade_is_baseline` |
| Reboot seen | A | reboot without facts change never seen | `test_reboot_detected_by_boot_id` |
| Hygiene guard | A | `openssh-server` recommended for removal | `test_guard_beats_every_rule` |
| `latest` state | A | check reports "no change" on an outdated package | shell: `test_latest_check_exit3_when_outdated` |
| Health caps | A | 20 CVEs give a negative score | `test_health_caps_and_floor` |
| Job signing v1 | A | apply/check signed v2, every agent refuses | `test_apply_check_keep_v1_comment` (byte-exact) |
| Job signing v2 | A | params re-encoded differently in Go | cli `TestParamsSignedAsBytes` on a monolith fixture |
| Inspect dispatch to an old agent | A | job queued forever | `test_inspect_refused_agent_too_old` |
| Live across processes | W | samples published in one process, stream in another sees none | `test_live_sample_via_redis_stream` (two app instances) |
| Live stop | W | agent stays at 2 s forever | cli `TestLiveStopsAtDeadlineWithoutServer` |
| Update halt across restart | A | next batch dispatched after a halt | `test_halted_run_never_advances` |
| `updates` operator keys | A | admin mints keys for it | `test_updates_operator_refuses_keys` |
| Quick action repeat | A | second "restart nginx" fails | `test_equal_action_reuses_version` |
| Capability sanitise | A | package name carries an instruction to the model | `test_sanitise_for_assistant_and_external_key` |

## 19. Demo environment and defence script

### 19.1 Environment `deploy/demo/`

- Three VMs with Multipass (or LXD) - `web-1` (Ubuntu 24.04), `web-2` (Ubuntu 24.04), `db-1`
  (Debian 12); a script `up.sh` creates them, installs the agent, enrols with labels
  (`role=web,env=prod`, `role=db,env=prod`).
- `break.sh` prepares the story:
  - `web-1`: pin an old `openssl` from the archive (security update pending), a venv in
    `/opt/app/.venv` with `requests==2.25.0` and `pyyaml==5.3` (known CVEs), `telnet`, `ftp`,
    `finger` installed with atimes set 120 days back, an old kernel left, `/var/log/big` filled to
    93 %, Redis in Docker published on `0.0.0.0:6379`, `PasswordAuthentication yes`;
  - `web-2`: clean, but `nginx` at a different version (consistency matrix);
  - `db-1`: a self-signed certificate expiring in 5 days, a cron job, NTP off.
- `stress.sh web-1` runs `stress-ng --cpu 2 --vm 1 --vm-bytes 70% -t 180s`.
- `intrude.sh web-1` adds a sudo user `backup` and opens `nc -l 0.0.0.0 4444` by hand.

### 19.2 Script (about 12 minutes)

1. **Fleet dashboard:** three machines, health 41 / 88 / 67, firing alert "disk > 90 % on web-1",
   2 critical CVEs, 1 certificate expiring. Switch to the **hex map**, then the **service map**:
   web-1 and web-2 -> db-1:5432, internet -> web-1:6379 in red.
2. **web-1 Overview:** health ring 41, radar sunk on Security and Hygiene, deductions list. Turn
   on **Live**: run `stress.sh` - CPU and per-core heatmap climb live, the CPU alert fires, the
   email arrives.
3. **Tools:** top processes shows `stress-ng`; **disk treemap** shows `/var/log/big`.
4. **Inventory:** packages, Python libraries in the venv, the Redis container, port 6379 public.
   **Fleet search** "openssl": two versions across machines.
5. **Vulnerabilities:** openssl and requests/pyyaml with fixed versions.
6. **Timeline:** run `intrude.sh` - within one heartbeat (30-60 s; ports and users are in the heartbeat
   facts, 2.1) "sudo granted to backup (manual)" and "port 4444
   opened (manual)" appear red, a notification arrives.
7. **Recommendations:** security updates, old kernel, autoremove, `telnet/ftp/finger` "not used for
   120 days", public Redis, "frees 410 MB". Tick, **Make a playbook**: typed steps, the gate passes,
   publish, apply - per-step report streams, drift check clean. **Quick action** "Disable SSH password
   login" and "Free disk space".
8. Rescan automatically: health **41 -> 86**, trend chart shows the jump with a marker "after
   v3".
9. **Updates:** a policy "security, prod" with `run-now`: a change request from *Updates*, approve it;
   canary web-2 first, soak (shortened to 2 min for the demo), gate checklist green, then the batch;
   show a halted run prepared earlier (a canary whose service was stopped by hand during soak) with the
   failing check and its numbers.
10. **Assistant:** "What happened on web-1 today and is anything still wrong?" - it reads changes,
    metrics and health, answers with a chart, proposes a change request to renew db-1's certificate;
    approve it in the inbox.
11. Close: the same safety path everywhere - nothing ran on a server without typed steps, a gate,
    a person's approval, a signature and a report; no SSH was given to anyone, including the AI.

---

### 19.3 Cut-line variant (PRs 1-22)

Without M3, M6, M10, M11, M12: step 1 shows the Fleet table with health and sparklines (no map or
service map); step 4 without the vulnerabilities count (health deducts for pending security updates
instead); step 5 is skipped; step 7 makes the playbook from recommendations but has no quick actions -
"free disk" is a recommendation-driven step; step 10 (assistant) becomes "next steps". About 9 minutes.

### 19.4 Before the defence

Pre-warm: enrol the VMs a day ahead (7-day charts, availability), run one full OSV scan, run `break.sh`
an hour before, check `deploy/demo/CHECKLIST.md`, keep a recording of the whole script as a fallback.

## 20. Risks

| Risk | Mitigation |
|---|---|
| Scope is large for the deadline | cut line in §17; each stage is useful alone |
| Metrics volume grows the database | 48 h raw, rollups, partitions dropped not deleted; load test in §18 |
| Deep scan slows a production machine | 30 s budget, `nice 10` and `ionice -c3` for the scan goroutine's commands, sections bounded |
| False "unused" removes something needed | confidence levels, guard list, never auto-applied, drift and rollback, dismissals |
| Secrets leak through inventory | P2 whitelists, redactor, tests with secret fixtures |
| Auto-update breaks production | canary, soak, gate, halt, rollback where possible, security-only for `auto` |
| Old agents | protocol negotiation, UI says "update the agent" |
| Prompt injection through package/process names | per-capability `sanitise` hook for every caller (M6), logs never sent to the model by a capability |
| Docker socket access is root-equivalent | read-only endpoints only, never `POST`; documented |

---

## 21. Open questions

1. Scan `/home/*` by default (venvs) - on with a switch, or off?
2. Metrics retention: 30 days of rollups by default, 90 for the demo?
3. Latest-version source for `outdated_library` (PyPI JSON / npm registry / deps.dev): which one,
   rate limits - until settled the rule is off.
4. Alert rules and update policies per team only, or also per organisation?
5. Demo VMs: Multipass on the laptop, or three cheap cloud VMs (more realistic, public IPs for the
   "public port" story)?
6. New frontend dependency `d3-force` for the service map - acceptable?
