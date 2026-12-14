# Machine insight wave

**Written:** 2026-12-14. **Status: plan.** **Where this file and `MACHINE_INSIGHT_PLAN.md` differ in a
technical detail, the plan wins**; this file keeps the decisions and their reasons. **Builds on:** `FLEET_SPEC.md` (A2, facts and heartbeat),
`VULNERABILITIES_SPEC.md` (OSV), `COMMAND_CHANNEL_SPEC.md` (jobs), `CHANGE_REQUESTS_SPEC.md`,
`CAPABILITIES_WAVE2_SPEC.md`, `NOTIFICATIONS_SPEC.md`.

Today an enrolled machine tells us what it **is** (OS, kernel, CPUs, memory, disks, apt/apk packages,
systemd services) with every heartbeat - today every 5 minutes, the playbook poll interval
(the build plan gives the heartbeat its own 30-second cadence). It does not tell us how it is **doing**, what else is installed
beyond the distribution's packages, or what of it should change. This wave turns the fleet from a
list of machines into a place that answers four questions about every one of them:

1. How is it doing right now and over the last week? (metrics)
2. What exactly is on it? (inventory)
3. What on it is dangerous, stale or unneeded? (vulnerabilities, package hygiene)
4. One number: how healthy is it, and why? (health score)

and closes the loop the product already owns: a finding becomes typed steps, a person approves them,
the agent applies them, the drift check confirms, the score goes up.

## Principles

| # | Principle | Reason |
|---|---|---|
| **P1** | **The agent reads, never runs foreign code.** Inventory comes from files (`/proc`, `/etc`, `dist-info`, `package.json`) and from the package manager's read-only queries (`dpkg-query`, `apt list`, `apt-get -s`, `apk`). Never `pip`, `npm`, `python -c` or anything that imports a third-party package | The agent runs as root; executing a package's code to list it would let any package run as root on every heartbeat |
| **P2** | **No secrets leave the machine.** Containers without `env`, users without hashes, processes without command lines, ports without connection peers | Facts are read by every viewer of the workspace and by operators |
| **P3** | **Cheap every heartbeat, heavy on a slow cadence.** Metrics ride every heartbeat; the deep scan (libraries, containers, upgradable, last-used) runs every 6 hours, at start and on request | A heartbeat must stay small and fast; a deep scan can take seconds |
| **P4** | **Everything bounded and schema-checked**, as facts are today (`domain/fleet/facts.py`): counts, string lengths, a total byte cap | A machine credential is a claim from a server we do not control |
| **P5** | **The score and every recommendation are computed by code**, each with the rule that produced it and its evidence. The model only explains and proposes steps | Reproducible, testable, defensible on a review; a model inventing a number is not |
| **P6** | **A recommendation never acts.** It becomes a draft playbook or a change request and takes the unchanged path: gate, denylist, four-eyes, signing, job, report, drift | The product's whole point; nothing in this wave bypasses it |
| **P7** | **Unknown is said, not shown as clean.** No apt cache for a month, `noatime` mounts, a scan that never ran: the UI says so | Same rule as `VULNERABILITIES_SPEC.md` V6 |

## Stages

| Stage | What | Repos | Size |
|---|---|---|---|
| **M1** | Live metrics: sample, store, chart, alert | cli, monolith, frontend | ~4 days |
| **M2** | Inventory v2 (deep scan): upgradable, libraries, containers, ports, users, reboot flag | cli, monolith, frontend | ~4 days |
| **M3** | Vulnerabilities across the whole inventory | monolith, frontend | ~2 days |
| **M4** | Package hygiene: what to upgrade, what to remove, one click to a playbook | cli, monolith, frontend | ~4 days |
| **M5** | Health score 0-100 per machine and fleet | monolith, frontend | ~2 days |
| **M6** | Assistant capabilities and the demo scenario | monolith, frontend | ~2 days |
| **M7** | Change timeline: every change on the machine, managed or not, with alerts | monolith, frontend | ~3 days |
| **M8** | Governed auto-updates: windows, canary, health gate, halt and downgrade | monolith, frontend | ~4 days |
| **M9** | Live mode: 2 s samples over SSE, top processes, log tail, disk treemap | cli, monolith, frontend | ~3 days |
| **M10** | More facts: hardware, network, schedules, security posture, TLS, watched configs | cli, monolith | ~3 days |
| **M11** | Fleet views: fleet map, service map, role consistency, availability, forecasts | monolith, frontend | ~4 days |
| **M12** | Quick actions: restart, reboot, free disk, renew certs, harden SSH | cli, monolith, frontend | ~3 days |

M1 and M2 are independent. M7 needs M2; M8 needs M1, M4 and M5; M9 needs M1; M10 extends M2; M11
needs M1 and M10; M12 needs M10 for its conditions.

**Build order (the defence priority, matching the PR table in `MACHINE_INSIGHT_PLAN.md` §16):** M1, M2,
M4, M5, M7, M9, M8 first (the story: see everything, live; know what changed; keep it healthy safely),
then M3, M6, M10, M11, M12. M9 comes before M8 because it brings the job changes (jobs without a
version) the later stages reuse. Cut line for the defence: plan §17. Rollback and compatibility per
stage: plan §2.6. M8 is built in a reduced form for the defence (plan §10.0).

Also: M3 and M4 need M2. M5 needs M1-M4 (it reads all of them, and degrades
to the parts that exist). M6 needs M5. Each stage is its own `*_SPEC.md` and its own PRs (cli,
monolith, frontend), written when the stage starts.

---

## M1. Live metrics

### Agent (`cli/internal/metrics/`)

Sampled every 5 seconds inside the agent, aggregated over the heartbeat interval and sent with the
heartbeat as `metrics` (not inside `facts`, so `facts_hash` and the stable blob never change because
of load):

| Field | Source | Aggregate |
|---|---|---|
| `cpu_percent` | deltas of `/proc/stat` (user+nice+system+irq+softirq+steal over total) | avg, max |
| `load1`, `load5`, `load15` | `/proc/loadavg` | last |
| `memory_used_mb`, `memory_available_mb` | `/proc/meminfo` (`MemTotal - MemAvailable`) | avg, max |
| `swap_used_mb` | `/proc/meminfo` | last |
| `disk_read_bps`, `disk_write_bps` | deltas of `/proc/diskstats`, whole disks only (no partitions, loop, ram) | avg |
| `net_rx_bps`, `net_tx_bps` | deltas of `/proc/net/dev`, without `lo`, `docker*`, `veth*`, `br-*` | avg |
| `processes` | count of numeric dirs in `/proc` | last |
| `disk_used_percent` per mount | the existing `disks` | last |
| `interval_seconds`, `samples` | | |

First heartbeat after start has no deltas: rates are `null`, not zero.

### Backend

- Heartbeat body gains optional `metrics` (`MetricsSample`, strict, bounded: 20 mounts, every number
  `ge=0`, percent `le=100`). An old agent sends none and nothing changes.
- Table `machine_metrics` (machine_id, at, the fields above as columns, `disks` as small `jsonb`),
  **partitioned by day**, raw kept **48 hours**; a rollup table `machine_metrics_5m` (avg/max per
  5 minutes) kept **30 days**. Both maintained by a SECURITY DEFINER function in the
  `operator_events_maintain()` pattern, run by a new `metrics-maintain` job; rollups by
  `metrics.rollup`, enqueued every 5 minutes by the worker's periodic loop (idempotent: `ON CONFLICT DO UPDATE` over a closed bucket).
- The heartbeat insert is one row in the heartbeat's transaction; the heartbeat gets its own 30 s
  cadence (today it rides the 5-minute playbook interval), 2 rows/min/machine, 5 760 per machine in 48 h.
- `GET /machines/{id}/metrics?range=1h|24h|7d|30d&fields=…`: 1h and 24h from raw (24h downsampled to
  2-minute bins in SQL), 7d and 30d from rollups. At most 720 points per series (plan §3.2).
- `GET /machines` listing gains `metrics_now` (last sample) and a 24h CPU sparkline (48 points) for
  the Fleet table; read from the rollup, one query for the page.

### Alerts

Workspace-level **alert rules** (admin+): `cpu_percent > X for N min`, `memory_used_percent`,
`disk_used_percent` per mount, `silent for N min` (no heartbeat), with a label selector. Evaluated
by a worker task every minute over the last samples; a firing and a resolving transition each write
one event to the existing notifications outbox (webhook or email). State in `alert_states`
(rule, machine, firing_since) so a rule fires once, not every minute. Defaults for a new workspace:
disk > 90 % for 5 min, silent (3 × the machine's heartbeat cadence, plan §2.0).

### Frontend

- Machine page: an **Overview** tab with four charts (CPU, memory, disk I/O, network), range switch,
  current values as stat tiles; disks as bars with used percent.
- Fleet table: CPU and memory now, a CPU sparkline, a red dot for a firing alert.
- Settings: an **Alerts** section with the rules (create, edit, mute).

### Tests that must exist

- cli: deltas across a counter wrap and across an agent restart; a disk added mid-interval; the first
  sample's rates are null.
- monolith: a sample with a negative or over-100 value is refused and the heartbeat still counts the
  machine as seen; the rollup of a bucket run twice equals one run; the 24h query never returns more
  than 720 points; an alert holding for exactly N minutes fires once and resolves once.

---

## M2. Inventory v2 (the deep scan)

`facts.schema` becomes `2` and gains failed units, listening ports and users (plan §2.1); the deep
scan is a second document,
`inventory`, posted to `POST /agent/inventory` (its own throttle: once per 5 minutes, failing
closed), stored as a **stable blob** (`inventory_hash`, the volatile part separately, as facts) with
a summary row in `machine_inventories`. It runs at agent start, every 6 hours, and when the server sets
`inventory_requested_at` (the heartbeat answer carries `scan: true`), so the UI has a "Rescan" button.

| Section | Source (read-only, P1) | Bounds |
|---|---|---|
| `upgradable` | `apt list --upgradable` (name, current, candidate, `security` when the origin is `*-security`); Alpine `apk version -l '<'` | 5 000 |
| `apt_cache_age_seconds` | mtime of `/var/lib/apt/lists` (`/var/cache/apk` on Alpine) | |
| `autoremovable` | `apt-get -s autoremove` lines `Remv` (a simulation) | 2 000 |
| `residual_configs` | `dpkg-query` status `config-files` | 2 000 |
| `kernels` | installed `linux-image-*` and the running `uname -r` | 50 |
| `manual` | `apt-mark showmanual`; Alpine `/etc/apk/world` | 5 000 |
| `python` | `*.dist-info/METADATA` (`Name`, `Version`) under `/usr/lib/python3*/dist-packages`, `/usr/local/lib/python3*/site-packages`, and virtualenvs (`pyvenv.cfg`) found under scan roots, depth 4 | 5 000 per root, 50 roots |
| `node` | `package.json` of `/usr/lib/node_modules/*`, `/usr/local/lib/node_modules/*` and top-level `node_modules/*` of projects under scan roots | same |
| `containers` | Docker Engine API on `/var/run/docker.sock`: name, image, image id, state, created, published ports. **Never `Config.Env`** (P2) | 500 |
| `images` | same API: repo tags, id, size, created | 500 |
| `listening` - **sent with the heartbeat facts, not the deep scan** (plan §2.1) | `/proc/net/tcp`, `tcp6`, `udp`, `udp6` in LISTEN, inode mapped to a pid through `/proc/*/fd`, then `comm` of that pid (the pid itself is not sent); flag `public` when bound to `0.0.0.0`/`::` | 1 000 |
| `users` - **sent with the heartbeat facts** (plan §2.1) | `/etc/passwd` entries with a login shell, uid, membership of `sudo`/`wheel`/`admin` from `/etc/group`. `/etc/shadow` is never opened | 1 000 |
| `reboot_required` | `/var/run/reboot-required` (+ `.pkgs`) | |
| `last_used` | see M4 | |

Scan roots: `/opt`, `/srv`, `/var/www`, `/home/*`, `/root`, configurable in the agent config
(`scan_roots`), skipping `node_modules` inside `node_modules`, `.git`, and network filesystems
(`nfs`, `cifs`, `fuse.*`). Total time budget 30 s; a section cut by a bound or the budget says
`truncated: true`.

### Backend

- `Inventory` model in `domain/fleet/inventory.py`, strict like `Facts`; the document is at most 2 MiB
  gzip-compressed and 8 MiB raw, 20 000 items in total (plan §4.1).
- Blob reference column joins `REFERENCES` in `postgres_blob_sweep.py`.
- `GET /machines/{id}/inventory` (view) and a section filter.
- **Fleet search** `GET /fleet/search?q=openssl&kind=package|python|node|image|port` - which machines
  have it, at which version. Backed by a flattened `machine_inventory_items` table (machine_id, kind,
  name, version, location, source) rewritten for that machine by the task `fleet.inventory_stored`,
  not in the request (plan §4.2), indexed on `(workspace_id, kind, name)`. Version filters `<`, `=` compare as
  text for MVP and say so.

### Frontend

- Machine page: an **Inventory** tab with sub-tabs Packages, Python, Node, Containers, Ports, Users;
  a search box, sortable tables, "last scanned …" and **Rescan**.
- Fleet: a search field "Find a package, library, image or port across the fleet".

### Tests that must exist

- cli: a `METADATA` with a malicious `Name` (newlines, 10 KB) is cut and validated; a symlink loop
  under a scan root terminates; a container with secrets in env produces a document with no env;
  `apt list` output with a localised header still parses (run with `LC_ALL=C`).
- monolith: storing a new inventory replaces that machine's search rows and no other machine's; a
  document over 2 MiB compressed or 8 MiB raw is refused with the machine still marked seen.

---

## M3. Vulnerabilities across the whole inventory

`VULNERABILITIES_SPEC.md` scans only what a playbook installs. Here the same OSV pipeline reads the
whole inventory:

- distribution packages from the **inventory** (`machine_inventory_items`, kind `package`), by their
  **source** package and version (`${source:Package}`), which the deep scan reports and OSV keys on
  (V1); facts keep binary names and are not used for this;
- Python libraries as ecosystem `PyPI`, Node as `npm` (OSV supports both by package and version);
- container images: out of scope for MVP (needs layer scanning), listed as "not scanned".

The `scan-packages` job takes triples from `machine_inventory_items` too; each triple is still asked
once and cached a day. `GET /machines/{id}/vulnerabilities`: fixable findings with severity, CVE,
fixed version and **which section** (apt, python, node); counts without a fix. Fleet table gets a
"critical / high fixable" column.

Severity: OSV's `severity` CVSS vector when present, else the distribution's priority, else
"unknown" (P7).

### Tests that must exist

- a PyPI name is normalised (`Django` / `django`, `_` / `-`) before the lookup, else every lookup
  misses silently;
- a machine whose apt cache is older than 7 days shows its findings with a "data may be stale" note.

---

## M4. Package hygiene: what to upgrade, what to remove

The question a person actually asks: "what on this server should I update, and what is just lying
there?". Each **recommendation** is a row with a `rule`, `confidence` (`certain`, `likely`,
`possible`), `evidence` (the facts it was derived from) and a `proposed_step`.

### Rules

| Rule | Derived from | Confidence | Proposed step |
|---|---|---|---|
| `security_update` | `upgradable` with `security` | certain | `package {name, state: latest}` |
| `fixable_vulnerability` | M3 finding with a fixed version | certain | `package latest` / for Python and Node: text advice, no step (P6: no module yet) |
| `update` | `upgradable` without `security` | certain | `package latest` |
| `autoremove` | `autoremovable` | certain | `package absent` per package |
| `residual_config` | `residual_configs` | certain | `package {state: purged}` (new state, see below) |
| `old_kernel` | `kernels` minus running minus the newest | certain | `package absent` |
| `reboot_pending` | `reboot_required` | certain | none; shown with the packages that asked for it |
| `idle_service` | service installed, disabled and inactive in every heartbeat for 14 days, its package `manual`, nothing depends on it | likely | `package absent` |
| `unused_program` | a `manual` package whose executables in `/usr/bin`, `/usr/sbin` were not accessed for 90 days (`last_used`), no reverse dependency installed, not running | possible | `package absent` |
| `outdated_library` | Python/Node library older than the latest release known to the registry | possible | text advice |
| `duplicate_runtime` | more than two `python3.X` or `nodejs` major versions | possible | text advice |

**Never recommended for removal**, whatever the rule says: packages with priority `required` or
`important` or `Essential: yes`; the running kernel; anything a playbook applied to this machine in
the last 30 days installs (`MachinePlaybooks`); anything whose file is the `exe` of a running process;
the agent itself; `openssh-server`, `sudo`, `systemd`, `apt`, `dpkg`, `apk-tools`, `ca-certificates`,
`tzdata` (a curated list in `domain/fleet/hygiene.py`).

### `last_used` (agent, deep scan only)

For candidates only - `manual` packages with no reverse dependency installed, at most 300 per scan -
the agent lists the package's executables (`dpkg -L`, `/lib/apk/db/installed`) and reports the newest
**atime** among them. Valid only when the mount is `relatime` or `strictatime` (relatime still updates
atime at most once a day, which is enough for "90 days"); on `noatime` the field is `null` and the
rule is not evaluated (P7). Running processes come from `/proc/*/exe`.

### Where it is computed

`domain/fleet/hygiene.py`, a pure function `recommend(facts, inventory, history, vulnerabilities,
applied_packages) -> list[Recommendation]`, evaluated when an inventory is stored and when the
vulnerability job updates a machine; results in `machine_recommendations` (replaced per machine), so
listings and the score read rows, not recompute. A person can **dismiss** a recommendation (stored by
rule + subject, with who and why); it stays dismissed until its evidence changes (a new version).

### From recommendation to change

1. On the machine's **Recommendations** tab the person ticks items (grouped: Security, Updates,
   Cleanup, Maybe unused) and presses **Make a playbook**.
2. The backend builds the steps (`package latest` / `absent` / `purged`), targets from the machine's
   OS, and returns a **draft** through the existing draft path (`POST /playbooks/validate` semantics:
   the whole gate runs).
3. The person publishes it and applies it to this machine (or to every machine with the same finding,
   by selector) - the existing job path, signed, reported per step.
4. The next deep scan (requested automatically after the job finishes) clears the recommendations,
   and the score (M5) moves.

An operator or the assistant reaches the same through `propose_playbook` / `open_change_request`, so
a person approves.

### New package states (compiler change)

`PackagePayload.state` gains `latest` and `purged`. The default stays `present`, so every existing
step's hash holds.

- `latest`: apt `apt-get install --only-upgrade -y <name>` when installed (install when not); apk
  `apk add --upgrade`. Drift check: `DRIFT` when the candidate differs from the installed version
  (`apt-cache policy` / `apk version`), so a check of an up-to-date machine reports "no change".
- `purged`: apt `apt-get purge -y`; on apk the same as `absent` (no config tracking), stated in the
  module docs.
- A `COMPILER_VERSION` bump; the catalog entry and the module library gate test gain both states;
  the Dockerfile, cloud-init and Ansible targets emit them from the same fragments.

### Tests that must exist

- The guard list wins over every rule: `openssh-server` autoremovable is still not recommended.
- A package installed by a playbook applied 10 days ago is never `unused_program`.
- `noatime` produces no `unused_program` at all, not "unused since 1970".
- shell, real images: `latest` on an up-to-date package changes nothing and its drift check exits 0;
  on an outdated one the check exits 3 and the apply upgrades it.
- A dismissed recommendation comes back when the package version changes.

---

## M5. Health score

One number 0-100 per machine, computed by `domain/fleet/health.py` from rows that already exist,
with every deduction listed. Five categories (Security, Reliability, Performance, Hygiene, Compliance), each 0-100, the overall
score their weighted average. **The checks, deductions, caps and weights live in one place:
`MACHINE_INSIGHT_PLAN.md` §7.1** (this file used to carry an earlier table; it is superseded).

Grades: ≥90 good, 70-89 fair, 50-69 poor, <50 critical. A silent machine (3 × its heartbeat cadence)
shows "unknown", no number. **Coverage** is shown beside the score: which checks had data (a machine
without a deep scan has a score over fewer checks, said explicitly, P7).

- Stored per machine when any input changes (`machine_health`: score, coverage, deductions `jsonb`)
  and a daily snapshot in `machine_health_daily` for a 30-day trend.
- Fleet score: the average over machines with a score, plus the worst three.
- The weights live in one table in code, with a test per row; changing them is a reviewed change, not
  a setting (P5).

### Frontend

- Machine page header: the score in a ring, grade, coverage, and the deductions as a list, each
  linking to its tab (Metrics, Vulnerabilities, Recommendations).
- Fleet table: a Health column, sortable; the Overview page: fleet score, trend, worst machines.

### Tests that must exist

- Caps hold: 20 critical vulnerabilities deduct the cap of plan §7.1 (45), not 300; the score never goes below 0.
- A machine with no inventory gets a score with lower coverage, never a deduction for missing data.

---

## M6. The assistant over all of it

New read capabilities in `application/capabilities/` (scope and selector rules as `CAPABILITIES_WAVE2_SPEC.md`):

| Capability | Returns |
|---|---|
| `get_machine_metrics` | series for a range, downsampled to ≤ 200 points, plus summary (avg, p95, max) |
| `search_inventory` | the fleet search of M2 |
| `get_machine_health` | score, coverage, deductions |
| `list_recommendations` | M4 rows for a machine or the fleet, by rule |

The roster gives them to the `fleet` and `insights` specialists; the chart tool already exists. With
`propose_playbook` the assistant turns chosen recommendations into a change request - a person
approves (P6). Free-text fields from the machine (package names, container names) go through a per-capability
`sanitise` hook applied for every caller, the assistant and external MCP keys alike (plan §8), so a
crafted package name cannot carry an instruction to the model.

---

## M7. Change timeline: what changed on the machine, and who did it

Every stored facts or inventory document has a hash; when it differs from the previous one, the
backend diffs the two (`domain/fleet/changes.py`, pure) and writes **change events** to
`machine_changes` (machine_id, at, kind, subject, before, after, attribution), kept a year:

| Kind | Example |
|---|---|
| `package_installed` / `removed` / `upgraded` / `downgraded` | `nginx 1.24.0-2 -> 1.24.0-2ubuntu7.3` |
| `library_*` | `requests 2.31.0 -> 2.32.3 (python, /opt/app/.venv)` |
| `service_started` / `stopped` / `enabled` / `disabled` / `failed` | |
| `port_opened` / `closed` (with `public`) | `6379/tcp on 0.0.0.0 by redis-server` |
| `user_added` / `removed`, `sudo_granted` / `revoked` | |
| `container_started` / `stopped`, `image_changed` | |
| `cron_added` / `removed`, `timer_*` (M10) | |
| `config_changed` (M10, watched files) | `/etc/ssh/sshd_config` hash changed |
| `kernel_changed`, `rebooted` (`boot_id`, sent with every heartbeat, changed) | |

**Attribution.** A change that falls inside a finished job's window on that machine and matches what
the job's steps manage (a package, a service, a user, a file path) is attributed to that job, its
version, its playbook and whoever approved it. A change during a job's window that its steps do not
name (a dependency, a config file rewritten by an upgrade) is `managed_indirect`. Everything else is
`unmanaged`. This is the drift of
the **whole machine**, not only of a playbook.

**Watch rules** (workspace, admin+, with defaults): an unmanaged `sudo_granted`, `user_added`, public
`port_opened`, `service_enabled` or `config_changed` on `/etc/ssh/*`, `/etc/sudoers*` raises a
notification. Diffing runs in the worker task `fleet.diff`, enqueued in the transaction that stores a
new hash; more than 200 changes of one kind become one `bulk` event. A section absent from the previous
snapshot is a baseline and produces no events (plan §9.1).

Frontend: a **Timeline** tab per machine (filters by kind, managed / unmanaged), and a fleet-wide feed;
a calendar heatmap of change counts per day (GitHub style).

Tests: the first document after enrolment produces no events (nothing to compare with); a package
upgraded by a job **and** by hand in the same window is attributed only if the job's steps name it;
an agent restart with identical facts produces nothing.

## M8. Governed auto-updates (what cron cannot do)

`unattended-upgrades` in cron updates everything at once and never knows if it broke something. Here
an **update policy** (workspace, admin+) says per selector:

- **what**: `security` only, or `all`, plus an exclude list (`postgresql*`, `linux-image*`);
- **when**: a maintenance window (days, hours, time zone);
- **how**: `canary` count (default 1) and `soak` minutes (default 30), then batches (default 25 %);
- **approval**: `auto` (no person, allowed only for `security`) or `ask` (opens a change request).

The worker builds the steps from M4's `security_update` / `update` recommendations (`package latest`
per package) and **opens a change request** as the built-in `updates` operator; an admin approves it
and the existing rollout dispatches to the canary. The worker never mints a version itself; `auto`
needs a system publisher and is refused until it exists (plan §10.0, §10.2).

**Health gate** after the canary's job, during the soak: the job succeeded; no new failed systemd
unit; services active before are active after; CPU and memory p95 within 1.5x of the 24h before; health
score not lower by more than 5; heartbeat alive. Any failure **halts** the rollout, notifies, and offers
(or with `auto_rollback` performs) a **downgrade** to the versions recorded before (`apt-get install
pkg=old`, possible only while the archive still carries that version - said when it does not). Every
decision is a row in `update_runs` and in the audit log.

Frontend: Settings -> Updates (policies); a **Rollouts** page with the stages (canary -> soak -> batches)
as a progress diagram, each gate check with its numbers.

Tests: a window that crosses midnight in the machine's time zone; a halted rollout never dispatches
the next batch even after a worker restart (state is in the row, not in memory); `auto` with
`all` is refused at save.

## M9. Live mode

- **Fast heartbeat**: while somebody has the machine page open, the heartbeat answer carries
  `live_until` (now + 5 min, extended by the page every minute) and the agent samples and sends every
  2 s. The API pushes new samples to the page over **SSE**: samples go through a Redis Stream and the
  `Signal` only wakes the stream (plan §11.1). After `live_until` the agent returns to its normal
  30 s cadence by itself.
- **Top processes** (on demand, a read-only job kind `inspect`): top ≤ 30 by CPU or memory, pid,
  `comm`, user name, CPU %, RSS. No command lines (P2).
- **Service log tail** (job kind `inspect`): `journalctl -u <unit> -n <≤500> -o json`, bounded to
  256 KiB, redacted on the machine, readable only by its requester and admins (plan §11.2), only for units that exist in facts, shown in a log viewer; never stored past 24 h. Lines are
  shown as text, never passed to a model unless a person sends them to the chat.
- **Disk usage** (job kind `inspect`): sizes of directories under a chosen path, depth 3, top 300,
  20 s budget - drawn as a **treemap** ("what ate the disk").

`inspect` jobs are read-only by construction: the agent has a fixed set of inspections and takes only
their parameters (a unit name from facts, a path from mounts), never a command.

Tests: a unit name with shell metacharacters is refused by the agent; `live_until` in the past stops
fast sampling even if the server never answers again.

## M10. More facts (cheap, mostly part of the deep scan)

| Group | What | Source |
|---|---|---|
| Hardware | CPU model, cores/threads, virtualisation (`kvm`, `docker`, `wsl`), cloud vendor and instance type from DMI, total RAM, disks with model and rotational flag | `/proc/cpuinfo`, `/sys/class/dmi/id/*`, `/sys/block/*` |
| Sensors | temperatures (`/sys/class/hwmon`), SMART health if `smartctl` exists | read-only |
| Network | interfaces, addresses, MAC, default route, DNS resolvers, **established connections aggregated** (peer address and port, count) | `/proc/net/*`, `/etc/resolv.conf` |
| Time | time zone, NTP synchronised, clock offset | `timedatectl show` |
| Schedules | crontabs (`/etc/crontab`, `/etc/cron.d`, `/var/spool/cron/crontabs`) and systemd timers with next run | files, `systemctl list-timers --output=json` |
| Boot | boot time, slowest units | `systemd-analyze blame` |
| Kernel events | OOM kills, segfaults, disk errors in the last 24 h (counts and process names) | `journalctl -k` |
| Log pressure | journal entries of priority `err` and worse per hour per unit (counts only) | `journalctl -p err --output=json` |
| Security posture | sshd settings (`PermitRootLogin`, `PasswordAuthentication`, port), firewall active and rule count (`ufw`, `nft`), fail2ban, AppArmor/SELinux mode, failed SSH logins per hour (count), last logins (user, time, source /24), SUID binaries outside packages, world-writable files in `/etc` | files, `sshd -T`, journal |
| TLS | certificates under `/etc/letsencrypt`, `/etc/ssl/certs` not shipped by a package, and served on listening ports: subject, issuer, expiry | files, a local TLS handshake |
| Watched configs | sha256 of `/etc/ssh/sshd_config*`, `/etc/sudoers*`, `/etc/nginx/**`, `/etc/hosts`, `/etc/fstab` (+ workspace list) for M7's `config_changed`; content never leaves the machine | files |

Each group becomes checks in M5 (new score categories: **Security**, **Reliability**,
**Performance**, **Hygiene**, **Compliance**, drawn as a radar chart) and events in M7:
certificate expires in < 14 days, NTP not synchronised, SSH password login on, firewall off, OOM kill in
the last day, failed-login spike.

## M11. Fleet views and diagrams

- **Fleet map**: a grid of hexagons, one per machine, coloured by health, CPU or memory (switch),
  grouped by a label (`role`, `env`); hover shows the numbers, click opens the machine.
- **Service map**: machines as nodes, edges from aggregated established connections (M10) whose peer
  is another enrolled machine (`web-1 -> db-1:5432`, line width by connection count); external peers
  collapsed into one "internet" node per port. Drawn as a force-directed graph.
- **Role consistency**: machines sharing a label compared package by package - "web-3 differs from
  web-1 and web-2: extra `telnet`, nginx 1.24.0-2 vs 1.24.0-2ubuntu7.3", as a matrix (machines x
  packages that differ).
- **Versions spread**: for a chosen package, a bar chart of machines per version.
- **Availability**: uptime % per machine per day from heartbeats (a gap over 2 minutes is down), a
  30-day strip per machine.
- **Forecasts**: disk full in N days (linear trend over 7 days of rollups, shown only with
  R² > 0.8), certificate expiry calendar.
- **Fleet dashboard**: fleet health trend, worst machines, open alerts, pending updates, fixable
  critical CVE count, changes per day heatmap.

## M12. Quick actions on a machine

Each is a one-step typed playbook built by the backend (never free text), going through the gate,
the policies and the job path; an admin dispatches it directly, an operator or the assistant proposes
it as a change request.

| Action | Steps |
|---|---|
| Restart / reload / stop / start a service | `service` |
| Reboot now (admin, typed confirmation), wait for the machine to come back, report | new job kind `reboot` (the agent schedules `systemctl reboot` after acknowledging; the job finishes when the heartbeat's `boot_id` changed; plan §2.2) |
| Free disk space, with an estimate first | `apt-get clean`, `journalctl --vacuum-size=200M`, `docker system prune -f` (opt-in), old kernels from M4 |
| Renew certificates | `certbot renew` (only when certbot is in the inventory) |
| Harden SSH | `line_in_file` on `/etc/ssh/sshd_config.d/00-scriptsh.conf` (sshd keeps the first value it reads, so `00-` beats `50-cloud-init.conf`) + `sshd -t` + `service reloaded` + a check that `sshd -T` shows the result; offered only when a key-based login exists (plan §14.2) |
| Close a public port | firewall rule step (`ufw deny`), only when `ufw` is active |
| Snapshot `/etc` before an apply | a tarball kept locally (last 5). Restoring one is **not** an action: it could bring back an old `/etc/shadow` or `sudoers`; a person restores by hand (plan §14.2) |

Deliberately **not**: a web terminal or an arbitrary command box. That would be SSH with extra steps,
the opposite of the product (`AGENT_WAVE.md`).

## Demo scenario (defence)

Two virtual machines (Ubuntu 24.04 and Debian 12), enrolled before the demo. Prepared state: an old
`openssl`, an outdated Python library with a known CVE, Redis listening on `0.0.0.0`, a 90 %-full
`/var`, a stale old kernel, `telnet` and `ftp` installed and never used.

1. **Fleet** shows both machines with live CPU sparklines, health 54 and 81.
2. Run `stress-ng` on one: the CPU chart climbs live, the alert fires, an email arrives.
3. Fleet search "openssl": which machine, which version.
4. Machine page: health 54 with its deductions - critical CVE in openssl, Redis public, disk 93 %,
   reboot pending.
5. **Recommendations**: security updates, autoremove, old kernel, "telnet: not used for 120 days".
   Tick, **Make a playbook**: typed steps, the gate passes, publish, apply to the machine.
6. Per-step report streams in; the drift check after it: clean; the rescan runs; health 54 -> 88.
7. In the chat: "why was web-1 slow at 14:00 and what else should I fix?" - the assistant reads
   metrics and recommendations, answers with a chart, proposes a change request for the rest; approve
   in the inbox.

## Out of scope

Container image layer scanning; Kubernetes; a web terminal or arbitrary commands; Windows and macOS; continuous per-process metrics (the top list
is an on-demand inspection, M9); log collection (a service log is an on-demand inspection, M9); Prometheus/OpenTelemetry metrics export; upgrading Python
or Node libraries by a step (no module for them yet). Disk-full forecasting is in (M11): a linear
trend, shown only when it fits (R² ≥ 0.8).

## Open questions

1. Metrics retention (48 h raw / 30 d rollups) - enough for the demo and cheap; longer needs real
   time-series storage (TimescaleDB), not now.
2. Scan roots default includes `/home/*`: useful for venvs, but it reads users' directories. Default
   on with a config switch, or off?
3. Registry lookups for `outdated_library` (latest version of a PyPI/npm package) need an external
   source (PyPI JSON API, npm registry, or deps.dev) - to verify which one, with rate limits, before
   M4; until then the rule is off.
4. Whether alert rules belong to a workspace or to an organisation (one rule for all teams).
