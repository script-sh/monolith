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
| `POST` | `/api/v1/agent/heartbeat` | machine credential | `204` (protocol 1), `200 {facts_schema, scan, live_until, live_interval_seconds}` (protocol 2, `MACHINE_INSIGHT_PLAN.md` 2.0-2.1); `401` revoked; `429` |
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

## Installing from one command (ONBOARDING_PLAN O0b, 2026-11-22; review r1)

`GET /install.sh` (no credentials, `include_in_schema=False`, guarded like `/pull` so no answer is
JSON, `Cache-Control: no-store`) serves a POSIX `sh` installer rendered from `PUBLIC_API_ORIGIN`,
`CLI_VERSION`, `CLI_SHA256_LINUX_AMD64`, `CLI_SHA256_LINUX_ARM64`, `CLI_RELEASES_URL` (default GitHub
Releases of `script-sh/cli`) and the signing key's id; any of them unset, or signing off, is
`404 # not configured` (`DEPLOY_SPEC.md` P17-P18).

- The server it names is **`PUBLIC_API_ORIGIN`** (https only), never the request's `Host` or forwarded
  scheme.
- The whole body is `main() { … }`, called by the last line, so a download cut anywhere runs nothing.
- It refuses non-root, non-Linux and a 32-bit userland (`getconf LONG_BIT`), maps `uname -m` to
  amd64/arm64, downloads `v<ver>/scriptsh-linux-<arch>` into a `mktemp` file with curl (`--proto =https
  --proto-redir =https --tlsv1.2 --connect-timeout 10 --max-time 300`) or wget (`-T 60`), compares
  `sha256sum` with the pinned value (served by us over TLS, a second channel from GitHub's) and only then
  installs `/usr/local/bin/scriptsh` 0755 through a staged file the exit trap removes.
- It ends with `scriptsh agent install --server <origin> --key-id <id> --token-stdin`, the token from its
  `--token` argument written to a pipe by the `printf` builtin.
- `CLI_RELEASES_URL` must be https; plain http only for `127.0.0.1`/`localhost` (the shell layer's fake
  release server).
- Every rendered value matches a strict pattern before it is quoted (`domain/fleet/install_script.py`).
- The token is in the argv of the `sh` that reads the script, and of `sudo`, and in shell history - the
  one-liner puts it there (`MACHINES_SPEC.md` M22) - and in no process the script starts, no
  environment and no output.

Tests: shellcheck as `sh` and refused values (`tests/unit/domain/test_install_script.py`); the endpoint,
including a `Host` with another port and a forwarded `http` rendering the configured origin
(`tests/e2e/test_install_endpoint.py`); and `tests/shell/test_install_scripts.py` on Debian (curl) and
Alpine (busybox wget) against a fake release server serving a different fake binary per arch: the happy
path (token on stdin only), a wrong checksum installs nothing, arm64 (a fake `uname`) gets its own binary
and a swapped pin refuses, a 32-bit userland is refused before downloading, and no prefix of the script
installs or runs anything. Mutation-checked: no `main` wrapper, the arm64 pin swapped, no 32-bit check,
the checksum skipped, the token in argv or in the environment.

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

## Security gap S12 - enrolment throttle and who sets labels (2026-11-27)

- **Throttle** (`application/fleet/enrol_throttle.py`): 10 enrolments per address (IPv6 /64) before the
  token is looked up, and 60 per token after, each per 10 minutes; past either, `429` with `Retry-After`.
  It fails **closed** (`429`, retry in 60 s) - an enrolment mints a credential and is a person's setup
  step, so a minute's delay costs little; an unresolved address shares one bucket.
- **Labels**: `machine_tokens.agent_labels bool NOT NULL DEFAULT false` (migration `b3d8f1a6c2e4`, expand
  only). Off - the default, and always for an onboarding token - the labels a machine sends at enrolment
  are **dropped** and an admin sets them (`PATCH /machines/{id}`); on, they are kept as before. Existing
  tokens get `false`, so their new machines enrol unlabelled from this release on. `POST …/machine-tokens
  {agent_labels?}`, `agent_labels` in every token response, and `labels` (what was kept) in the enrol
  response so the agent can say its labels were not applied.
- Test: `test_fleet.py::test_a_machine_names_its_own_labels_only_when_its_token_allows_and_enrolment_is_throttled`
  (mutation-checked, both halves). The e2e helper `machine_token` turns `agent_labels` on, since most tests
  select machines by the labels they enrol with.
