# Fleet - machines as entities, with facts

**Written:** 2026-11-01. **Status:** backend built 2026-11-01 (migration `e8b3f1a6c2d9`); the CLI and the frontend follow. **Governs:** `AGENT_WAVE.md` A2. **Builds on:**
`MACHINES_SPEC.md` (machine tokens, the pull audit), `script-sh/cli` `CLI_SPEC.md` phase 2 (the agent).

Today a "machine" is whatever a machine token pulled with: one token on fifty servers is one row on
the Machines tab, and the platform knows nothing about any of them beyond an address and a run report.
A person cannot see the fleet; an agent cannot plan against it. This spec makes each server a record
of its own - enrolled once, with its own credential, labels to address it by, a heartbeat that says
it is alive, and **facts** that say what it is.

## Decisions

### Identity

| # | Decision | Reason |
|---|---|---|
| **E1** | A **machine** is a row of its workspace: id (uuid), name, labels, the machine token it enrolled with, a credential hash and prefix, enrolled / last seen / revoked times, last address, agent version, and its latest facts | One server, one record; everything else in the wave (jobs, change requests, MCP) addresses machines by id or by label |
| **E2** | **Enrolment:** `POST /api/v1/agent/enroll` with `Authorization: Bearer ssmt_…` (a live machine token) and `{name, labels, facts}` -> `201 {machine_id, credential}`; the credential is shown **once** | The machine token becomes the enrolment key an admin already knows how to mint, scope and revoke (`MACHINES_SPEC.md`); nothing new to hand out |
| **E3** | The **credential** is `ssmc_` + 43 url-safe characters (32 random bytes), stored as sha256 hex plus its first 12 characters. It opens `/pull` and run reports **as the token it enrolled with** (that token's scope, read live) and the agent endpoints for **this** machine; it is never an API credential | A leaked server credential is one machine, revocable on its own; the token's scope stays the single place access is decided (M4) |
| **E4** | Revoking the enrolling token disables every machine enrolled with it; revoking a machine disables only that machine. Either answers the agent `401`, after which it stops and says to re-enrol | Revoking a token must still close every door it opened - including the doors it opened indirectly |
| **E5** | At most **500** live machines per workspace; enrolment beyond it is `409 machine_limit` | Bounded rows, as every other workspace collection |
| **E6** | A pull or run report made with a machine credential is audited as `machine` with the machine's id; its identity key is `host:<machine id>`, so the Machines tab shows **one row per server**, labelled with the machine's name | The point of the spec: fifty servers are fifty rows |

### Heartbeat and facts

| # | Decision | Reason |
|---|---|---|
| **E7** | `POST /api/v1/agent/heartbeat {agent_version, facts_hash, facts?}` with the credential, on every agent tick. The server records the time, the source address and the version; it stores `facts` when they are sent. The agent sends facts when their hash changed or six hours have passed | Liveness costs one small request; facts cost bandwidth only when something changed |
| **E8** | At most one heartbeat per machine per **20 s** (`429` beyond, the agent backs off), failing open on the limiter like the pull | A broken agent loop must not become a request flood, and a cache outage must not mark a fleet dead |
| **E9** | **Online** means seen within 15 minutes (three default intervals) | One rule the list, the API and later the jobs agree on |
| **E10** | Facts are a versioned, bounded document (`schema: 1`), validated on arrival, at most 2 MiB: hostname; OS (`ID`, `VERSION_ID`, pretty name); kernel; architecture; CPUs; memory; up to 20 mounted filesystems with size and free space; installed packages as `{manager: apt\|apk, items: {name: version}}` (at most 10 000, else truncated and marked so); up to 1 000 services with active / enabled; uptime; when collected | What a person or an agent needs to decide what a playbook will do there - which OS family, what is already installed, what runs, whether there is room |
| **E11** | Stated, not hidden: **nothing else** is collected - no environment, users, files, processes, command lines or network addresses beyond the request's source address. The help of `scriptsh agent` says what is sent | A fleet agent that collects everything is a liability its users have to explain to their own auditors |
| **E12** | Facts are kept as the **latest** document per machine, not a history | History is what the run reports and drift checks are; a fact archive is a later decision |

### Labels and selectors

| # | Decision | Reason |
|---|---|---|
| **E13** | Labels are `key=value` (`[a-z0-9][a-z0-9_.-]{0,62}` = `[A-Za-z0-9_.-]{0,63}`), at most 20 per machine, one value per key; set at enrolment (`--label`) and changed by admins | Kubernetes taught everyone this shape; one value per key keeps a selector unambiguous |
| **E14** | A **selector** `role=web,env=prod` matches machines carrying every pair (AND). It filters the list today and addresses jobs in A3 | Groups without a group entity to keep in sync |

### API

| Method | Path | Needs | Answers |
|---|---|---|---|
| `POST` | `/api/v1/agent/enroll` | machine token | `201 {machine_id, credential}`; `409 machine_limit`; `422` for a bad name, labels or facts |
| `POST` | `/api/v1/agent/heartbeat` | machine credential | `204`; `401` revoked; `429` |
| `GET` | `/api/v1/workspaces/{id}/machines?selector=&q=&status=online\|offline\|revoked&limit=&offset=` | view | `{items: [MachineSummary], total}` |
| `GET` | `/api/v1/machines/{id}` | view | `Machine` with its facts |
| `PATCH` | `/api/v1/machines/{id}` `{name?, labels?}` | manage | `Machine` |
| `DELETE` | `/api/v1/machines/{id}` | manage | `204` - revokes; the row and its history stay |

`MachineSummary = {id, workspace_id, name, labels, os, arch, agent_version, enrolled_at, last_seen_at, online,
revoked_at, token: {id, name} | null}`; `Machine = MachineSummary + {facts, facts_at, last_address}`.

### Clients

- **CLI:** `scriptsh agent enroll --server … [--label k=v]… [--name …]` (the machine token from
  `SCRIPTSH_TOKEN` or a prompt) stores the credential in the agent's state (`0600`) and forgets the
  token; `agent install` enrols first when the state has no credential; `agent run` pulls, reports
  and heartbeats with the credential and collects facts in Go (`/etc/os-release`, `uname`,
  `/proc/meminfo`, `/proc/mounts` + `statfs`, `dpkg-query` / `apk info`, `systemctl` / `rc-status`).
  An agent installed before keeps working with its machine token and simply is not a machine.
- **Frontend:** **Fleet** in the sidebar - the current workspace's machines with search, a label
  filter and online status; a machine's page with its facts, labels (editable by admins) and
  **Revoke**. The playbook's Machines tab shows enrolled servers by name.

## As built

- `domain/fleet/` (machine, labels, selector, facts), `application/fleet/use_cases.py` (`EnrolMachine`,
  `Heartbeat`, `Fleet`, `live_machine`), `routers/fleet.py`; `PullIdentity._host` resolves a
  credential to its machine and its token; `Origin.machine(..., machine_id)` keys `host:<id>`.
- Labels are stored as a JSONB object, so a selector is one `@>` on a GIN index.
- Facts are stored by `BLOB_STORE_SPEC.md`: the stable part (all but `collected_at`,
  `uptime_seconds`, `disks`) is a blob named by `facts_hash`, the rest is `facts_volatile`, and the
  list reads only the summary columns `facts_hostname`, `facts_os_id`, `facts_os_version_id`,
  `facts_arch`.
- Mutation-checked: the revoked machine, the token's scope and liveness, the `host:` key, unknown
  facts fields, the selector, the heartbeat throttle.

## Out of scope

Jobs and the command channel (A3), fact history, alerts on a machine going offline (later, through
notifications), Windows and macOS facts, inventory import from clouds.

## Tests that must exist

- e2e: enrolment with a live machine token returns a credential once; with a revoked or expired
  token, or another kind of token, it is `401`; the 501st machine is `409`.
- e2e: a credential pulls exactly what its token's scope allows, read live (narrowing the token
  narrows the machine); revoking the machine, or the token, makes both its pull and its heartbeat
  `401`/`404` as an anonymous pull would be.
- e2e: two machines enrolled with one token are two rows on the playbook's Machines tab.
- e2e: a heartbeat updates last seen; facts over the limits are refused or truncated as E10 says; a
  second heartbeat within 20 s is `429`.
- e2e: a selector matches only machines carrying every pair; a viewer cannot change labels.
- CLI: facts collection on Debian and Alpine images produces a document the server accepts.
